import math
import re
import unicodedata
from typing import Dict, List, Sequence, Tuple

from bookwatch.arrival_catalog.contracts import GazetteerVolCatalogItem
from bookwatch.reverse_matcher.contracts import GazetteerVolRecallHit, GazetteerVolRecallResult

_BKW_DOC_TOK_RE = re.compile(r"[0-9a-zA-Z一-鿿]+")

# 订阅标签可能存放的元数据键（编目/订阅系统的不同命名约定均兼容）。
_BKW_SUBSCRIPTION_TAG_KEYS: Tuple[str, ...] = (
    "subscription_tags",
    "subscribe_tags",
    "watch_tags",
    "sub_tags",
    "topic_tags",
    "keyword_tags",
    "keywords",
    "tags",
)


def bkw_doc_tokens(book_arrival: GazetteerVolCatalogItem) -> List[str]:
    bkw_pass = str(book_arrival.bkw_meta.get("passage", ""))
    bkw_comb = f"{book_arrival.gazetteer_title} {book_arrival.gazetteer_code} {' '.join(book_arrival.bkw_tags)} {bkw_pass}".lower()
    bkw_base = _BKW_DOC_TOK_RE.findall(bkw_comb)
    bkw_pcs = list(bkw_base)
    for bkw_tk in bkw_base:
        if any("一" <= ch <= "鿿" for ch in bkw_tk) and len(bkw_tk) >= 2:
            for bkw_bi in range(len(bkw_tk) - 1):
                bkw_pcs.append(bkw_tk[bkw_bi:bkw_bi + 2])
    return bkw_pcs


def bkw_query_subterms(bkw_terms: Sequence[str]) -> List[str]:
    bkw_out: List[str] = []
    bkw_seen = set()
    for bkw_tm in bkw_terms:
        bkw_cl = bkw_tm.lower().strip()
        if bkw_cl and bkw_cl not in bkw_seen:
            bkw_seen.add(bkw_cl)
            bkw_out.append(bkw_cl)
        if any("一" <= ch <= "鿿" for ch in bkw_cl) and len(bkw_cl) >= 2:
            for bkw_bi in range(len(bkw_cl) - 1):
                bkw_bg = bkw_cl[bkw_bi:bkw_bi + 2]
                if bkw_bg not in bkw_seen:
                    bkw_seen.add(bkw_bg)
                    bkw_out.append(bkw_bg)
    return bkw_out


def bkw_normalize_phrase(bkw_text: str) -> str:
    """NFKC 归一、去除组合音标与空白并小写，用于标签/省域的稳定比对。"""
    bkw_nfkc = unicodedata.normalize("NFKC", str(bkw_text or ""))
    bkw_bare = "".join(ch for ch in bkw_nfkc if not unicodedata.combining(ch))
    return re.sub(r"\s+", "", bkw_bare).lower()


def bkw_bm25_scores(
    book_arrivals: Sequence[GazetteerVolCatalogItem],
    bkw_qterms: Sequence[str],
    bkw_bscale: float = 1.0,
) -> Tuple[Dict[str, float], Dict[str, Tuple[str, ...]]]:
    bkw_ndocs = len(book_arrivals)
    if bkw_ndocs == 0:
        return {}, {}
    bkw_exp_q = bkw_query_subterms(bkw_qterms)
    bkw_tok_map = {it.vol_id: bkw_doc_tokens(it) for it in book_arrivals}
    bkw_avg = sum(len(t) for t in bkw_tok_map.values()) / float(bkw_ndocs)
    if bkw_avg <= 0.0:
        return {}, {}
    bkw_df: Dict[str, int] = {}
    for bkw_tlist in bkw_tok_map.values():
        for bkw_ut in set(bkw_tlist):
            bkw_df[bkw_ut] = bkw_df.get(bkw_ut, 0) + 1

    bkw_scores: Dict[str, float] = {}
    bkw_m_map: Dict[str, Tuple[str, ...]] = {}
    for book_arrival in book_arrivals:
        bkw_dtoks = bkw_tok_map[book_arrival.vol_id]
        bkw_dlen = len(bkw_dtoks)
        bkw_tf: Dict[str, int] = {}
        for bkw_t in bkw_dtoks:
            bkw_tf[bkw_t] = bkw_tf.get(bkw_t, 0) + 1
        bkw_tot = 0.0
        bkw_matched: List[str] = []
        bkw_blob = f"{book_arrival.gazetteer_title} {book_arrival.gazetteer_code} {' '.join(book_arrival.bkw_tags)} {book_arrival.bkw_meta.get('passage', '')}".lower()
        for bkw_qt in bkw_exp_q:
            bkw_fr = bkw_tf.get(bkw_qt, 0)
            if bkw_fr == 0 and bkw_qt in bkw_blob:
                bkw_fr = 1
            if bkw_fr > 0:
                bkw_matched.append(bkw_qt)
                bkw_dfv = bkw_df.get(bkw_qt, 1)
                bkw_idf = math.log(1.0 + (bkw_ndocs - bkw_dfv + 0.5) / (bkw_dfv + 0.5))
                bkw_den = bkw_fr + 1.5 * (0.25 + 0.75 * (bkw_dlen / bkw_avg))
                bkw_tot += bkw_idf * (bkw_fr * 2.5) / bkw_den
        if bkw_tot > 0.0:
            bkw_scores[book_arrival.vol_id] = bkw_tot * bkw_bscale
            bkw_m_map[book_arrival.vol_id] = tuple(sorted(set(bkw_matched)))
    return bkw_scores, bkw_m_map


def bkw_subscription_tag_terms(book_arrival: GazetteerVolCatalogItem) -> List[str]:
    """收集卷册上全部订阅标签：编目 tags 与元数据中的订阅标签列表。"""
    bkw_tags: List[str] = [str(t).strip() for t in book_arrival.bkw_tags if str(t).strip()]
    for bkw_key in _BKW_SUBSCRIPTION_TAG_KEYS:
        if bkw_key == "tags":
            continue
        bkw_val = book_arrival.bkw_meta.get(bkw_key)
        if isinstance(bkw_val, (list, tuple, set)):
            bkw_tags.extend(str(t).strip() for t in bkw_val if str(t).strip())
        elif isinstance(bkw_val, str) and bkw_val.strip():
            # 允许 "松江府志,舆图" 之类的分隔字符串。
            bkw_tags.extend(part.strip() for part in re.split(r"[,，;；|/、\s]+", bkw_val) if part.strip())
    bkw_seen = set()
    bkw_out: List[str] = []
    for bkw_t in bkw_tags:
        bkw_nk = bkw_normalize_phrase(bkw_t)
        if bkw_nk and bkw_nk not in bkw_seen:
            bkw_seen.add(bkw_nk)
            bkw_out.append(bkw_t)
    return bkw_out


def bkw_tag_alignment_score(
    book_arrival: GazetteerVolCatalogItem,
    bkw_qterms: Sequence[str],
) -> Tuple[float, Tuple[str, ...]]:
    """订阅标签通道的精确对齐打分。

    以“标签短语 ↔ 查询词”的整串相等/包含为主、中文二元组重叠为辅；
    只要订阅标签对得上（例如新到舆图/补遗附册），即使正文词路零命中也召回。
    """
    bkw_qnorms = [bkw_normalize_phrase(t) for t in bkw_qterms]
    bkw_qnorms = [q for q in bkw_qnorms if q]
    bkw_qbigrams: set = set()
    for bkw_q in bkw_qnorms:
        if len(bkw_q) >= 2 and any("一" <= ch <= "鿿" for ch in bkw_q):
            bkw_qbigrams.update(bkw_q[i:i + 2] for i in range(len(bkw_q) - 1))
        else:
            bkw_qbigrams.add(bkw_q)

    bkw_score = 0.0
    bkw_matched: List[str] = []
    for bkw_tag in bkw_subscription_tag_terms(book_arrival):
        bkw_tn = bkw_normalize_phrase(bkw_tag)
        if not bkw_tn:
            continue
        bkw_evidence = 0.0
        for bkw_q in bkw_qnorms:
            if bkw_tn == bkw_q:
                bkw_evidence = max(bkw_evidence, 1.0)
            elif len(bkw_tn) >= 2 and len(bkw_q) >= 2 and (bkw_tn in bkw_q or bkw_q in bkw_tn):
                bkw_evidence = max(bkw_evidence, 0.8)
            else:
                bkw_t_bi = {bkw_tn[i:i + 2] for i in range(len(bkw_tn) - 1)} if len(bkw_tn) >= 2 else {bkw_tn}
                bkw_shared = [bg for bg in bkw_t_bi & bkw_qbigrams if len(bg) == 2 and any("一" <= ch <= "鿿" for ch in bg)]
                if len(bkw_shared) >= 2:
                    bkw_evidence = max(bkw_evidence, min(0.7, 0.45 + 0.08 * len(bkw_shared)))
        if bkw_evidence > 0.0:
            bkw_score += 0.55 * bkw_evidence
            if bkw_tag not in bkw_matched:
                bkw_matched.append(bkw_tag)
    return min(1.65, bkw_score), tuple(sorted(set(bkw_matched)))


def bkw_secondary_channel_score(
    book_arrival: GazetteerVolCatalogItem,
    bkw_qterms: Sequence[str],
    bkw_tzone: str,
    bkw_sscale: float = 1.0,
) -> Tuple[float, str]:
    bkw_watchers = list(book_arrival.bkw_meta.get("subscribers", []))
    bkw_wb = min(1.0, 0.25 * len(bkw_watchers))
    bkw_cl = book_arrival.gazetteer_code.lower()
    bkw_ph = 0.45 if any(t and (t in bkw_cl or bkw_cl in t) for t in bkw_qterms) else 0.0
    bkw_zb = 0.30 if (bkw_tzone and book_arrival.province_era == bkw_tzone) else 0.0
    return (bkw_wb + bkw_ph + bkw_zb) * bkw_sscale, "bkw_reverse_watch"


def bkw_subscription_channel(
    book_arrival: GazetteerVolCatalogItem,
    bkw_qterms: Sequence[str],
    bkw_tzone: str,
    bkw_sscale: float = 1.0,
) -> Tuple[float, Tuple[str, ...], bool]:
    """订阅标签 + 编码 + 关注者 + 省域的第二路召回打分。

    返回（通道分，命中标签，是否具备相关性证据）。省域/关注者只做排序加权，
    不能单独把无关卷册送入候选。
    """
    bkw_tag_score, bkw_tag_terms = bkw_tag_alignment_score(book_arrival, bkw_qterms)
    bkw_sec_raw, _ = bkw_secondary_channel_score(book_arrival, bkw_qterms, bkw_tzone, bkw_sscale=1.0)
    bkw_code_hit = bkw_sec_raw > 0.0 and any(
        t and (str(t).lower() in book_arrival.gazetteer_code.lower() or book_arrival.gazetteer_code.lower() in str(t).lower())
        for t in bkw_qterms
    )
    bkw_eligible = bkw_tag_score > 0.0 or bkw_code_hit
    bkw_score = (bkw_tag_score + bkw_sec_raw) * bkw_sscale
    return bkw_score, bkw_tag_terms, bkw_eligible


def bkw_ips_weight(bkw_exp_pos: int) -> float:
    bkw_p = max(1, int(bkw_exp_pos))
    bkw_prop = 1.0 / math.log2(bkw_p + 1.0)
    return min(2.0, 1.0 / bkw_prop)


def _bkw_dual_pass(
    bkw_vis_items: Sequence[GazetteerVolCatalogItem],
    bkw_qterms: Sequence[str],
    bkw_tzone: str,
    bkw_bscale: float,
    bkw_sscale: float,
    bkw_tier: int,
) -> List[GazetteerVolRecallHit]:
    # 指定省域朝代时严格分区：外省异代卷册不得进入本路候选，也不做跨区补位。
    bkw_pool = [it for it in bkw_vis_items if not bkw_tzone or it.province_era == bkw_tzone]
    if not bkw_pool:
        return []
    bkw_bmap, bkw_mmap = bkw_bm25_scores(bkw_pool, bkw_qterms, bkw_bscale=bkw_bscale)

    bkw_smap: Dict[str, float] = {}
    bkw_tmap_terms: Dict[str, Tuple[str, ...]] = {}
    for book_arrival in bkw_pool:
        bkw_sv, bkw_tt, bkw_eligible = bkw_subscription_channel(
            book_arrival, bkw_qterms, bkw_tzone, bkw_sscale=bkw_sscale
        )
        if bkw_eligible:
            bkw_smap[book_arrival.vol_id] = bkw_sv
            bkw_tmap_terms[book_arrival.vol_id] = bkw_tt

    # 两路分别按原始分排序，再以 RRF 秩融合；任一路缺席的候选记末位秩。
    bkw_bord = sorted(bkw_bmap, key=lambda iid: (-bkw_bmap[iid], iid))
    bkw_sord = sorted(bkw_smap, key=lambda iid: (-bkw_smap[iid], iid))
    bkw_brk = {iid: idx + 1 for idx, iid in enumerate(bkw_bord)}
    bkw_srk = {iid: idx + 1 for idx, iid in enumerate(bkw_sord)}
    bkw_imap = {it.vol_id: it for it in bkw_pool}

    bkw_union = sorted(set(bkw_bmap) | set(bkw_smap), key=lambda iid: (-(bkw_bmap.get(iid, 0.0) + bkw_smap.get(iid, 0.0)), iid))
    bkw_out: List[GazetteerVolRecallHit] = []
    for bkw_iid in bkw_union:
        bkw_ra = bkw_brk.get(bkw_iid, len(bkw_bord) + 1)
        bkw_rb = bkw_srk.get(bkw_iid, len(bkw_sord) + 1)
        bkw_rrf = (1.0 / (60.0 + bkw_ra)) + (1.0 / (60.0 + bkw_rb))
        bkw_iw = bkw_ips_weight(bkw_imap[bkw_iid].gazetteer_exp_pos)
        bkw_matched = tuple(sorted(set(bkw_mmap.get(bkw_iid, ())) | set(bkw_tmap_terms.get(bkw_iid, ()))))
        if bkw_iid in bkw_bmap and bkw_iid in bkw_smap:
            bkw_note = "bkw_dual_channel_rrf"
        elif bkw_iid in bkw_bmap:
            bkw_note = "bkw_lexical_term_index"
        else:
            bkw_note = "bkw_subscription_tag_recall"
        bkw_out.append(
            GazetteerVolRecallHit(
                vol_id=bkw_iid,
                bkw_bm25=bkw_bmap.get(bkw_iid, 0.0),
                bkw_sec_raw=bkw_smap.get(bkw_iid, 0.0),
                bkw_rrf=bkw_rrf * (0.85 + 0.15 * bkw_iw),
                bkw_ips=bkw_iw,
                bkw_matched=bkw_matched,
                bkw_ch_note=bkw_note,
                bkw_tier=bkw_tier,
            )
        )
    bkw_out.sort(key=lambda h: (-h.bkw_rrf, h.vol_id))
    return bkw_out


def bkw_execute_recall(
    bkw_vis_items: Sequence[GazetteerVolCatalogItem],
    bkw_qterms: Sequence[str],
    bkw_tzone: str = "",
    bkw_all_masked: bool = False,
    bkw_mreason: str = "",
    bkw_bscale: float = 1.0,
    bkw_sscale: float = 1.0,
) -> GazetteerVolRecallResult:
    if bkw_all_masked:
        return GazetteerVolRecallResult(
            bkw_status=bkw_mreason or "BKW_ALL_MASKED",
            bkw_tier_used=0,
            bkw_trace=("bkw:all_candidates_masked",),
            bkw_hits=(),
        )
    if not bkw_vis_items:
        return GazetteerVolRecallResult(
            bkw_status="BKW_CORPUS_EMPTY",
            bkw_tier_used=0,
            bkw_trace=("bkw:visible_corpus_empty",),
            bkw_hits=(),
        )
    bkw_trc: List[str] = ["bkw:tier0_strict_visible_recall", "bkw:subscription_tag_channel_armed"]
    bkw_rhits = _bkw_dual_pass(bkw_vis_items, bkw_qterms, bkw_tzone, bkw_bscale, bkw_sscale, bkw_tier=0)

    # 省域朝代为硬性分区：指定分区零命中时保留空配额，绝不放宽到外省异代卷册补位。
    if not bkw_rhits and bkw_tzone:
        bkw_trc.append("bkw:zone_strict_empty_quota_held_no_cross_zone_backfill")
        return GazetteerVolRecallResult(
            bkw_status="BKW_ZERO_RELEVANT_HITS",
            bkw_tier_used=0,
            bkw_trace=tuple(bkw_trc),
            bkw_hits=(),
        )

    if not bkw_rhits:
        bkw_trc.append("bkw:zero_relevant_hits")
        return GazetteerVolRecallResult(
            bkw_status="BKW_ZERO_RELEVANT_HITS",
            bkw_tier_used=0,
            bkw_trace=tuple(bkw_trc),
            bkw_hits=(),
        )
    if any(h.bkw_ch_note == "bkw_subscription_tag_recall" for h in bkw_rhits):
        bkw_trc.append("bkw:subscription_tag_only_attachments_recalled")
    if any(h.bkw_ch_note == "bkw_dual_channel_rrf" for h in bkw_rhits):
        bkw_trc.append("bkw:dual_channel_rrf_fused")
    bkw_tu = bkw_rhits[0].bkw_tier
    bkw_code = "BKW_RELAXED_OK" if bkw_tu > 0 else "BKW_OK"
    return GazetteerVolRecallResult(
        bkw_status=bkw_code,
        bkw_tier_used=bkw_tu,
        bkw_trace=tuple(bkw_trc),
        bkw_hits=tuple(bkw_rhits),
    )
