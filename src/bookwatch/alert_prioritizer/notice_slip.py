"""按志书归并卷册并签发“一部志书一个通知位”的通知单分组逻辑。

业务规则（与到库检索通知单约定对应）：

1. 编目上同属一部志书的正文、舆图、补遗等卷册归并为同一个通知位；
2. 领头册按读者意图选择：专等舆图/补遗的查询优先领头对应附件卷册，
   只记得书名的查询以正文（全本代表册）领头；
3. 通知单文案必须让只记得书名的人一眼看出本批到的是全本还是仅附件；
4. 归并身份优先取编目显式工作号、词典等价组、规范代码族、共享志书标签、
   题名核心，多重信号经并查集对称归并，避免异书误并。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from bookwatch.arrival_catalog.contracts import GazetteerVolCatalogItem
from bookwatch.reverse_matcher.contracts import GazetteerVolRecallHit

# 卷册角色编码与中文标签。
BKW_PART_MAIN = "main_text"
BKW_PART_ATLAS = "atlas"
BKW_PART_SUPPLEMENT = "supplement"
BKW_PART_ATTACHMENT = "attachment"
BKW_PART_VOLUME = "volume"

BKW_PART_LABELS: Dict[str, str] = {
    BKW_PART_MAIN: "正文",
    BKW_PART_ATLAS: "舆图",
    BKW_PART_SUPPLEMENT: "补遗",
    BKW_PART_ATTACHMENT: "附件",
    BKW_PART_VOLUME: "卷册",
}

# 角色判定关键词（按“附件特征优先”的顺序匹配）。
_BKW_ATLAS_KEYWORDS: Tuple[str, ...] = ("舆图", "地图", "图集", "舆地", "图册", "图折", "折页", "atlas", "map")
_BKW_SUPPLEMENT_KEYWORDS: Tuple[str, ...] = (
    "补遗", "补编", "增补", "拾遗", "勘误", "补刊", "续补", "补正", "supplement", "addendum", "errata",
)
_BKW_ATTACHMENT_KEYWORDS: Tuple[str, ...] = ("附录", "附册", "附件", "别册", "副册", "附卷", "attachment", "appendix")
_BKW_MAIN_KEYWORDS: Tuple[str, ...] = ("正文", "全本", "全文", "定本", "main_text", "complete")
_BKW_VOLUME_RANGE_RE = re.compile(r"卷\s*[0-9０-９一二三四五六七八九十百千零]+\s*(?:[至\-—~～到]\s*[0-9０-９一二三四五六七八九十百千零]+)?")
_BKW_SPLIT_SEG_RE = re.compile(r"[\s·・|｜/／]+|[（(【\[][^）)】\]]*[）)】\]]")
_BKW_WORK_MARKER_RE = re.compile(r"[志記记录録略考谱譜鉴鑑]|府志|县志|州志|厅志|镇志")
_BKW_GENERIC_TAGS = {
    "水利", "舆图", "地图", "补遗", "补编", "勘误", "附录", "附件", "正文", "松江", "徽州", "嘉兴",
    "特藏", "影印本", "线装", "校勘", "修复", "善本", "手抄本", "刻本", "排印", "铅印", "民国", "清代",
}

_BKW_META_ROLE_KEYS: Tuple[str, ...] = ("part_role", "part_kind", "volume_kind", "part_type", "catalog_role", "volume_role")
_BKW_META_WORK_KEYS: Tuple[str, ...] = (
    "work_id", "gazetteer_work_id", "work_key", "cluster_key", "series_id", "gazetteer_id", "bibliographic_work_id",
)


def bkw_normalize_text(bkw_text: Any) -> str:
    """NFKC 归一、去组合音标、去空白并小写。"""
    bkw_nfkc = unicodedata.normalize("NFKC", str(bkw_text or ""))
    bkw_bare = "".join(ch for ch in bkw_nfkc if not unicodedata.combining(ch))
    return re.sub(r"\s+", "", bkw_bare).lower()


def bkw_query_part_intent(query_text: str, query_terms: Sequence[str] = ()) -> str:
    """从查询文本/扩展词判断读者专等的卷册角色（舆图/补遗/正文）。"""
    bkw_blob = bkw_normalize_text(f"{query_text or ''} {' '.join(query_terms or ())}")
    if any(bkw_normalize_text(k) in bkw_blob for k in _BKW_ATLAS_KEYWORDS):
        return BKW_PART_ATLAS
    if any(bkw_normalize_text(k) in bkw_blob for k in _BKW_SUPPLEMENT_KEYWORDS):
        return BKW_PART_SUPPLEMENT
    if any(bkw_normalize_text(k) in bkw_blob for k in _BKW_ATTACHMENT_KEYWORDS):
        return BKW_PART_ATTACHMENT
    if any(bkw_normalize_text(k) in bkw_blob for k in _BKW_MAIN_KEYWORDS):
        return BKW_PART_MAIN
    return ""


def _bkw_role_from_keyword_blob(bkw_blob: str) -> str:
    """在一段已归一文本中按附件特征优先级识别角色。"""
    if any(k in bkw_blob for k in _BKW_ATLAS_KEYWORDS):
        return BKW_PART_ATLAS
    if any(k in bkw_blob for k in _BKW_SUPPLEMENT_KEYWORDS):
        return BKW_PART_SUPPLEMENT
    if any(k in bkw_blob for k in _BKW_ATTACHMENT_KEYWORDS):
        return BKW_PART_ATTACHMENT
    if any(k in bkw_blob for k in _BKW_MAIN_KEYWORDS):
        return BKW_PART_MAIN
    return ""


def bkw_detect_part_role(book_arrival: GazetteerVolCatalogItem) -> Tuple[str, str]:
    """识别单卷册在一部志书中的角色，返回 (role_code, 中文标签)。

    判定顺序：编目显式角色元数据 → 题名描述段（空格/括号后的附册说明）→
    精确角色标签 → 无分隔题名整体关键词 → 卷次范围 → 默认正文卷。
    """
    for bkw_key in _BKW_META_ROLE_KEYS:
        bkw_raw = book_arrival.bkw_meta.get(bkw_key)
        if bkw_raw is None:
            continue
        bkw_role = _bkw_map_explicit_role(str(bkw_raw))
        if bkw_role:
            return bkw_role, BKW_PART_LABELS[bkw_role]

    bkw_title = str(book_arrival.gazetteer_title or "")
    bkw_segments = [seg for seg in _BKW_SPLIT_SEG_RE.split(bkw_title) if seg and seg.strip()]
    # 题名首段通常是志书正名；其后的描述段（“附舆图折页”“补遗勘误附册”“卷一至卷八”）才是卷册角色。
    for bkw_seg in bkw_segments[1:]:
        bkw_role = _bkw_role_from_keyword_blob(bkw_normalize_text(bkw_seg))
        if bkw_role:
            return bkw_role, BKW_PART_LABELS[bkw_role]
        if _BKW_VOLUME_RANGE_RE.search(bkw_seg):
            return BKW_PART_MAIN, BKW_PART_LABELS[BKW_PART_MAIN]

    # 标签中的精确角色词（如标签恰好是“舆图”）是强编目信号。
    for bkw_tag in book_arrival.bkw_tags:
        bkw_tn = bkw_normalize_text(bkw_tag)
        for bkw_role_code, bkw_label in BKW_PART_LABELS.items():
            if bkw_tn == bkw_normalize_text(bkw_label) or bkw_tn == bkw_role_code:
                return bkw_role_code, bkw_label

    # 无分隔符题名（如“松江府志舆图册”）整体扫描；志书正名内部偶含“补编”
    # （如《徽州水利考补编》），仅在没有空格描述段时才走此兜底。
    bkw_role = _bkw_role_from_keyword_blob(bkw_normalize_text(bkw_title))
    if bkw_role:
        return bkw_role, BKW_PART_LABELS[bkw_role]
    if _BKW_VOLUME_RANGE_RE.search(bkw_title):
        return BKW_PART_MAIN, BKW_PART_LABELS[BKW_PART_MAIN]
    return BKW_PART_MAIN, BKW_PART_LABELS[BKW_PART_MAIN]


def _bkw_map_explicit_role(bkw_raw: str) -> str:
    bkw_n = bkw_normalize_text(bkw_raw)
    if not bkw_n:
        return ""
    if "舆图" in bkw_n or "地图" in bkw_n or "atlas" in bkw_n or "map" in bkw_n:
        return BKW_PART_ATLAS
    if "补遗" in bkw_n or "补编" in bkw_n or "勘误" in bkw_n or "supplement" in bkw_n or "addendum" in bkw_n:
        return BKW_PART_SUPPLEMENT
    if "附录" in bkw_n or "附件" in bkw_n or "附册" in bkw_n or "attachment" in bkw_n:
        return BKW_PART_ATTACHMENT
    if "正文" in bkw_n or "全本" in bkw_n or "main" in bkw_n or "text" in bkw_n:
        return BKW_PART_MAIN
    if "volume" in bkw_n or "卷" in bkw_n:
        return BKW_PART_VOLUME
    return ""


def bkw_code_family(gazetteer_code: str) -> str:
    """从规范代码提取志书代码族，如 GAZ-SJ-1929 / GAZ-SJ-MAP → GAZ-SJ。"""
    bkw_m = re.match(r"^\s*([A-Za-z]{1,8})[-_]([A-Za-z0-9]{1,12})[-_][A-Za-z0-9._-]{1,24}", str(gazetteer_code or ""))
    if not bkw_m:
        return ""
    return f"{bkw_m.group(1).upper()}-{bkw_m.group(2).upper()}"


def bkw_title_core(gazetteer_title: str) -> str:
    """提取题名正名核心：取首个分隔段并剥除尾部卷册/附件说明。"""
    bkw_title = str(gazetteer_title or "")
    bkw_core = _BKW_SPLIT_SEG_RE.split(bkw_title, maxsplit=1)[0] if _BKW_SPLIT_SEG_RE.search(bkw_title) else bkw_title
    bkw_core = re.sub(
        r"(?:附|含|带|并)?\s*(?:舆图|地图|图集|补遗|补编|增补|拾遗|勘误|附录|附件|附册|正文|全本|卷[0-9０-９一二三四五六七八九十百千零至\-—~～到]+).*$",
        "",
        bkw_core,
    )
    return bkw_normalize_text(bkw_core)


def bkw_is_work_like_tag(bkw_tag: str) -> bool:
    bkw_t = str(bkw_tag or "").strip()
    bkw_n = bkw_normalize_text(bkw_t)
    if len(bkw_n) < 3 or bkw_t in _BKW_GENERIC_TAGS or bkw_n in {bkw_normalize_text(x) for x in _BKW_GENERIC_TAGS}:
        return False
    return bool(_BKW_WORK_MARKER_RE.search(bkw_t)) or len(bkw_n) >= 6


def bkw_build_work_phrase_index(bkw_rules: Sequence[Any], bkw_at: str) -> Dict[str, str]:
    """从词典规则构造“规范短语/最佳别名 → 志书组键”索引（仅生效窗口内规则）。"""
    bkw_index: Dict[str, str] = {}
    bkw_source_best: Dict[str, Tuple[int, str, str]] = {}
    for bkw_rule in bkw_rules:
        bkw_es = str(getattr(bkw_rule, "bkw_eff_start", ""))
        bkw_ee = str(getattr(bkw_rule, "bkw_eff_end", ""))
        if bkw_es and bkw_ee and not (bkw_es <= bkw_at < bkw_ee):
            continue
        bkw_group = str(getattr(bkw_rule, "bkw_equiv_grp", "") or "").strip() or str(getattr(bkw_rule, "bkw_rule_id", "")).strip()
        bkw_key = bkw_group
        bkw_canon = bkw_normalize_text(getattr(bkw_rule, "bkw_canon_dst", ""))
        if bkw_canon:
            bkw_index.setdefault(bkw_canon, bkw_key)
        bkw_src = bkw_normalize_text(getattr(bkw_rule, "bkw_alias_src", ""))
        if bkw_src:
            bkw_prio = int(getattr(bkw_rule, "bkw_rule_prio", 10) or 10)
            bkw_rid = str(getattr(bkw_rule, "bkw_rule_id", ""))
            bkw_prev = bkw_source_best.get(bkw_src)
            # 同一起源短语取优先级最高者，优先级相同按规则号稳定排序。
            if bkw_prev is None or (bkw_prio, tuple(-ord(c) for c in bkw_rid)) > (bkw_prev[0], tuple(-ord(c) for c in bkw_prev[2])):
                bkw_source_best[bkw_src] = (bkw_prio, bkw_key, bkw_rid)
    for bkw_src, (_prio, bkw_key, _rid) in bkw_source_best.items():
        bkw_index.setdefault(bkw_src, bkw_key)
    # 长短语优先匹配，避免短别名遮蔽规范名。
    return dict(sorted(bkw_index.items(), key=lambda kv: (-len(kv[0]), kv[0])))


@dataclass(frozen=True)
class BkwWorkCluster:
    bkw_cluster_key: str
    bkw_member_ids: Tuple[str, ...]


def bkw_item_identity_labels(
    book_arrival: GazetteerVolCatalogItem,
    bkw_work_phrases: Optional[Dict[str, str]] = None,
) -> List[str]:
    """收集单个卷册的全部志书同一性信号标签（带命名空间）。"""
    bkw_labels: List[str] = []
    for bkw_key in _BKW_META_WORK_KEYS:
        bkw_val = book_arrival.bkw_meta.get(bkw_key)
        if bkw_val is not None and str(bkw_val).strip():
            bkw_labels.append(f"meta:{bkw_key}={bkw_normalize_text(bkw_val)}")
    bkw_family = bkw_code_family(book_arrival.gazetteer_code)
    if bkw_family:
        bkw_labels.append(f"code_family:{bkw_family}")
    for bkw_tag in book_arrival.bkw_tags:
        if bkw_is_work_like_tag(bkw_tag):
            bkw_labels.append(f"work_tag:{bkw_normalize_text(bkw_tag)}")
    bkw_core = bkw_title_core(book_arrival.gazetteer_title)
    if bkw_core and len(bkw_core) >= 2:
        bkw_labels.append(f"title_core:{bkw_core}")
    if bkw_work_phrases:
        bkw_blob = bkw_normalize_text(
            f"{book_arrival.gazetteer_title} {' '.join(book_arrival.bkw_tags)} "
            f"{' '.join(str(v) for v in book_arrival.bkw_meta.values() if isinstance(v, str))}"
        )
        for bkw_phrase, bkw_group in bkw_work_phrases.items():
            if bkw_phrase and bkw_phrase in bkw_blob:
                bkw_labels.append(f"lex:{bkw_group}")
                break
    return bkw_labels


def bkw_cluster_hits(
    bkw_hits: Sequence[GazetteerVolRecallHit],
    bkw_imap: Dict[str, GazetteerVolCatalogItem],
    bkw_work_phrases: Optional[Dict[str, str]] = None,
) -> List[BkwWorkCluster]:
    """把召回卷册按志书同一性并查集归并，簇顺序沿用召回排序首次出现顺序。"""
    bkw_ids = [h.vol_id for h in bkw_hits if h.vol_id in bkw_imap]
    bkw_parent: Dict[str, str] = {iid: iid for iid in bkw_ids}

    def bkw_find(node: str) -> str:
        root = node
        while bkw_parent[root] != root:
            root = bkw_parent[root]
        while bkw_parent[node] != node:
            nxt = bkw_parent[node]
            bkw_parent[node] = root
            node = nxt
        return root

    def bkw_union(a: str, b: str) -> None:
        ra, rb = bkw_find(a), bkw_find(b)
        if ra != rb:
            if ra < rb:
                bkw_parent[rb] = ra
            else:
                bkw_parent[ra] = rb

    bkw_item_labels: Dict[str, List[str]] = {}
    bkw_label_members: Dict[str, List[str]] = {}
    for iid in bkw_ids:
        bkw_labels = bkw_item_identity_labels(bkw_imap[iid], bkw_work_phrases)
        bkw_item_labels[iid] = bkw_labels
        for bkw_label in bkw_labels:
            bkw_label_members.setdefault(bkw_label, []).append(iid)
    for bkw_members in bkw_label_members.values():
        for bkw_other in bkw_members[1:]:
            bkw_union(bkw_members[0], bkw_other)

    bkw_groups: Dict[str, List[str]] = {}
    bkw_first_order: List[str] = []
    for iid in bkw_ids:
        root = bkw_find(iid)
        if root not in bkw_groups:
            bkw_groups[root] = []
            bkw_first_order.append(root)
        bkw_groups[root].append(iid)

    bkw_clusters: List[BkwWorkCluster] = []
    for root in bkw_first_order:
        bkw_members = tuple(bkw_groups[root])
        bkw_clusters.append(
            BkwWorkCluster(
                bkw_cluster_key=bkw_resolve_cluster_key(bkw_members, bkw_imap, bkw_item_labels),
                bkw_member_ids=bkw_members,
            )
        )
    return bkw_clusters


def bkw_resolve_cluster_key(
    bkw_member_ids: Sequence[str],
    bkw_imap: Dict[str, GazetteerVolCatalogItem],
    bkw_item_labels: Optional[Dict[str, Sequence[str]]] = None,
) -> str:
    """为归并簇生成稳定的通知位键：显式工作号 > 词典组 > 代码族 > 志书标签 > 题名核心 > 首册。"""
    bkw_labels_all: List[str] = []
    for iid in bkw_member_ids:
        if bkw_item_labels and iid in bkw_item_labels:
            bkw_labels_all.extend(bkw_item_labels[iid])
        else:
            bkw_labels_all.extend(bkw_item_identity_labels(bkw_imap[iid]))

    for bkw_label in bkw_labels_all:
        if bkw_label.startswith("meta:"):
            return "work:" + bkw_label.split("=", 1)[1]
    for bkw_label in bkw_labels_all:
        if bkw_label.startswith("lex:"):
            return bkw_label[4:]
    for bkw_label in bkw_labels_all:
        if bkw_label.startswith("code_family:"):
            return "code:" + bkw_label.split(":", 1)[1]
    for bkw_label in bkw_labels_all:
        if bkw_label.startswith("work_tag:"):
            return "tag:" + bkw_label.split(":", 1)[1]
    for bkw_label in bkw_labels_all:
        if bkw_label.startswith("title_core:"):
            return "title:" + bkw_label.split(":", 1)[1]
    return f"vol:{bkw_member_ids[0]}"


def bkw_cluster_arrival_kind(bkw_roles: Sequence[str]) -> Tuple[str, bool]:
    """根据簇内角色集合判定到馆形态：全本含附件 / 仅正文 / 仅附件 / 未分类。"""
    bkw_role_set = set(bkw_roles)
    bkw_has_main = BKW_PART_MAIN in bkw_role_set
    bkw_has_attachment = bool(bkw_role_set & {BKW_PART_ATLAS, BKW_PART_SUPPLEMENT, BKW_PART_ATTACHMENT})
    if bkw_has_main and bkw_has_attachment:
        return "complete_set", True
    if bkw_has_main:
        return "main_only", True
    if bkw_has_attachment:
        return "attachments_only", False
    return "unclassified", False


def bkw_order_part_labels(bkw_roles: Sequence[str]) -> Tuple[str, ...]:
    """按 正文 → 舆图 → 补遗 → 附件 → 卷册 的业务顺序输出中文角色标签。"""
    bkw_order = (BKW_PART_MAIN, BKW_PART_ATLAS, BKW_PART_SUPPLEMENT, BKW_PART_ATTACHMENT, BKW_PART_VOLUME)
    bkw_present = set(bkw_roles)
    bkw_labels: List[str] = []
    for bkw_role in bkw_order:
        if bkw_role in bkw_present:
            bkw_labels.append(BKW_PART_LABELS[bkw_role])
    for bkw_role in sorted(bkw_present - set(bkw_order)):
        bkw_labels.append(BKW_PART_LABELS.get(bkw_role, bkw_role))
    return tuple(bkw_labels)


_BKW_ROLE_ORDER_INDEX: Dict[str, int] = {
    BKW_PART_MAIN: 0,
    BKW_PART_ATLAS: 1,
    BKW_PART_SUPPLEMENT: 2,
    BKW_PART_ATTACHMENT: 3,
    BKW_PART_VOLUME: 4,
}


def bkw_role_order_index(bkw_role: str) -> int:
    return _BKW_ROLE_ORDER_INDEX.get(bkw_role, 9)


def bkw_display_work_title(bkw_gazetteer_title: str) -> str:
    """取志书正名用于通知单抬头：首个题名分段并剥除同段内的卷册/附件尾巴。"""
    bkw_title = str(bkw_gazetteer_title or "").strip()
    bkw_segments = [seg.strip() for seg in _BKW_SPLIT_SEG_RE.split(bkw_title) if seg and seg.strip()]
    bkw_core = bkw_segments[0] if bkw_segments else bkw_title
    bkw_core = re.sub(
        r"(?:附|含|带|并)?\s*(?:舆图|地图|图集|补遗|补编|增补|拾遗|勘误|附录|附件|附册|正文|全本|卷[0-9０-９一二三四五六七八九十百千零至\-—~～到]+).*$",
        "",
        bkw_core,
    ).strip()
    return bkw_core or bkw_title


def bkw_build_notice_title(
    bkw_work_title: str,
    bkw_arrival_kind: str,
    bkw_part_labels: Sequence[str],
    bkw_member_count: int,
    bkw_lead_title: str,
    bkw_lead_label: str,
) -> str:
    """生成面向采编员/读者的通知单标题，明确全本与附件构成。"""
    bkw_labels = "、".join(bkw_part_labels)
    bkw_slot_note = f"同书 {bkw_member_count} 册合占 1 个通知位"
    if bkw_arrival_kind == "complete_set":
        bkw_body = f"全本到馆（正文＋{bkw_labels.replace('正文、', '', 1) if bkw_labels.startswith('正文、') else bkw_labels}）"
    elif bkw_arrival_kind == "main_only":
        bkw_body = "正文全本到馆"
    elif bkw_arrival_kind == "attachments_only":
        bkw_body = f"本批仅到{bkw_labels}等附件、未见正文全本"
    else:
        bkw_body = f"新到 {bkw_labels or '卷册'}"
    return f"《{bkw_work_title}》到馆通知单：{bkw_body}；{bkw_slot_note}；领头册：{bkw_lead_title}（{bkw_lead_label}）"
