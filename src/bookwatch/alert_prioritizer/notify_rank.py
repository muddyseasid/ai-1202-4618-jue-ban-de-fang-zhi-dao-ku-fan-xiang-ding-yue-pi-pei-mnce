import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from bookwatch.arrival_catalog.contracts import GazetteerVolCatalogItem
from bookwatch.reverse_matcher.contracts import GazetteerVolRecallHit
from bookwatch.circulation_stats.contracts import GazetteerVolResolvedSignal
from bookwatch.alert_prioritizer.contracts import (
    GazetteerVolRankedEntry,
    GazetteerVolNoticeSlip,
    GazetteerVolSlipMember,
)
from bookwatch.alert_prioritizer.notice_slip import (
    BKW_PART_MAIN,
    bkw_cluster_hits,
    bkw_cluster_arrival_kind,
    bkw_detect_part_role,
    bkw_build_notice_title,
    bkw_display_work_title,
    bkw_order_part_labels,
    bkw_role_order_index,
    bkw_query_part_intent,
)


def bkw_stable_softmax(bkw_logits: Sequence[float], bkw_temp: float = 1.0) -> List[float]:
    if not bkw_logits:
        return []
    bkw_t = max(1e-6, float(bkw_temp))
    bkw_sc = [float(x) / bkw_t for x in bkw_logits]
    bkw_pk = max(bkw_sc)
    bkw_ex = [math.exp(x - bkw_pk) for x in bkw_sc]
    bkw_dn = sum(bkw_ex)
    if bkw_dn <= 0.0:
        return [1.0 / len(bkw_logits) for _ in bkw_logits]
    return [v / bkw_dn for v in bkw_ex]


def bkw_volume_score(
    bkw_hit: GazetteerVolRecallHit,
    book_arrival: GazetteerVolCatalogItem,
    bkw_sig: GazetteerVolResolvedSignal,
) -> float:
    """单卷册融合排序分（沿用既有 RRF + 基础分 + 品相 z 分 + 放宽惩罚公式）。"""
    bkw_tp = bkw_hit.bkw_tier * 0.25
    return (
        bkw_hit.bkw_rrf * 32.0
        + book_arrival.bkw_base_score * 1.2
        + max(-0.4, min(0.4, bkw_sig.bkw_zscore * 0.15))
        - bkw_tp
    )


def bkw_rank_volume_records(
    bkw_hits: Sequence[GazetteerVolRecallHit],
    bkw_imap: Dict[str, GazetteerVolCatalogItem],
    bkw_smap: Dict[str, GazetteerVolResolvedSignal],
) -> List[Dict[str, Any]]:
    """对全部召回卷册打分并按分数稳定排序（归簇前不截断，保证附册不丢）。"""
    bkw_records: List[Dict[str, Any]] = []
    for bkw_hit in bkw_hits:
        book_arrival = bkw_imap[bkw_hit.vol_id]
        bkw_sig = bkw_smap[bkw_hit.vol_id]
        bkw_val = bkw_volume_score(bkw_hit, book_arrival, bkw_sig)
        bkw_role, bkw_role_label = bkw_detect_part_role(book_arrival)
        bkw_records.append(
            {
                "vol_id": book_arrival.vol_id,
                "item": book_arrival,
                "hit": bkw_hit,
                "sig": bkw_sig,
                "score": bkw_val,
                "role": bkw_role,
                "role_label": bkw_role_label,
            }
        )
    bkw_records.sort(key=lambda r: (-r["score"], r["vol_id"]))
    return bkw_records


def bkw_choose_cluster_lead(
    bkw_members: Sequence[Dict[str, Any]],
    bkw_intent_role: str,
) -> Dict[str, Any]:
    """选择通知领头册：查询专等某类卷册时优先该角色，否则以正文代表册领头，再取最高分。"""
    if bkw_intent_role:
        bkw_intent_matches = [r for r in bkw_members if r["role"] == bkw_intent_role]
        if bkw_intent_matches:
            return sorted(bkw_intent_matches, key=lambda r: (-r["score"], r["vol_id"]))[0]
    bkw_main = [r for r in bkw_members if r["role"] == BKW_PART_MAIN]
    if bkw_main:
        return sorted(bkw_main, key=lambda r: (-r["score"], r["vol_id"]))[0]
    return sorted(bkw_members, key=lambda r: (-r["score"], r["vol_id"]))[0]


def bkw_work_display_title(
    bkw_cluster_key: str,
    bkw_members: Sequence[Dict[str, Any]],
    bkw_lead: Dict[str, Any],
) -> str:
    """取志书展示名：优先正文册题名正名，其次领头册题名正名，最后回退簇键。"""
    for bkw_rec in bkw_members:
        if bkw_rec["role"] == BKW_PART_MAIN:
            bkw_name = bkw_display_work_title(bkw_rec["item"].gazetteer_title)
            if bkw_name:
                return bkw_name
    bkw_lead_name = bkw_display_work_title(str(bkw_lead["item"].gazetteer_title))
    return bkw_lead_name or bkw_cluster_key


def bkw_build_slot_plan(
    bkw_hits: Sequence[GazetteerVolRecallHit],
    bkw_imap: Dict[str, GazetteerVolCatalogItem],
    bkw_smap: Dict[str, GazetteerVolResolvedSignal],
    bkw_limit: int,
    bkw_query_text: str = "",
    bkw_query_terms: Sequence[str] = (),
    bkw_work_phrases: Optional[Dict[str, str]] = None,
) -> Tuple[List[GazetteerVolRankedEntry], List[GazetteerVolNoticeSlip], Dict[str, int]]:
    """卷册打分 → 志书归簇 → 领头选择 → 配额与通知单签发。

    返回（每个志书通知位一个 RankedEntry、通知单列表、配额映射）。
    """
    if not bkw_hits:
        return [], [], {}

    bkw_records_by_id = {r["vol_id"]: r for r in bkw_rank_volume_records(bkw_hits, bkw_imap, bkw_smap)}
    bkw_clusters = bkw_cluster_hits(bkw_hits, bkw_imap, bkw_work_phrases)
    bkw_intent_role = bkw_query_part_intent(bkw_query_text, bkw_query_terms)

    bkw_slot_records: List[Dict[str, Any]] = []
    for bkw_cluster in bkw_clusters:
        bkw_members = [bkw_records_by_id[iid] for iid in bkw_cluster.bkw_member_ids if iid in bkw_records_by_id]
        if not bkw_members:
            continue
        bkw_members_sorted = sorted(bkw_members, key=lambda r: (-r["score"], r["vol_id"]))
        bkw_lead = bkw_choose_cluster_lead(bkw_members_sorted, bkw_intent_role)
        # 通知单成员按编目业务顺序排列（正文→舆图→补遗→附件），领头标记单独保留。
        bkw_members_display = sorted(
            bkw_members_sorted,
            key=lambda r: (bkw_role_order_index(r["role"]), -r["score"], r["vol_id"]),
        )
        bkw_roles = [r["role"] for r in bkw_members_display]
        bkw_arrival_kind, bkw_is_complete = bkw_cluster_arrival_kind(bkw_roles)
        bkw_part_labels = bkw_order_part_labels(bkw_roles)
        bkw_work_title = bkw_work_display_title(bkw_cluster.bkw_cluster_key, bkw_members_display, bkw_lead)
        bkw_notice_title = bkw_build_notice_title(
            bkw_work_title,
            bkw_arrival_kind,
            bkw_part_labels,
            len(bkw_members_display),
            str(bkw_lead["item"].gazetteer_title),
            str(bkw_lead["role_label"]),
        )
        bkw_channel_notes = tuple(
            sorted({str(r["hit"].bkw_ch_note) for r in bkw_members_display if r["hit"].bkw_ch_note})
        )
        bkw_slot_score = max(float(r["score"]) for r in bkw_members_sorted)
        bkw_slot_records.append(
            {
                "cluster_key": bkw_cluster.bkw_cluster_key,
                "members": bkw_members_display,
                "lead": bkw_lead,
                "roles": bkw_roles,
                "arrival_kind": bkw_arrival_kind,
                "is_complete": bkw_is_complete,
                "part_labels": bkw_part_labels,
                "work_title": bkw_work_title,
                "notice_title": bkw_notice_title,
                "channels": bkw_channel_notes,
                "score": bkw_slot_score,
            }
        )

    # 通知单按志书相关度排列；同分时按簇键稳定排序。
    bkw_slot_records.sort(key=lambda s: (-s["score"], s["cluster_key"]))
    bkw_limit_n = max(1, int(bkw_limit))
    bkw_selected = bkw_slot_records[:bkw_limit_n]
    bkw_probs = bkw_stable_softmax([s["score"] for s in bkw_selected], bkw_temp=1.0)

    bkw_entries: List[GazetteerVolRankedEntry] = []
    bkw_slips: List[GazetteerVolNoticeSlip] = []
    bkw_quotas: Dict[str, int] = {}
    for bkw_slot_idx, bkw_slot in enumerate(bkw_selected):
        bkw_lead = bkw_slot["lead"]
        bkw_members = bkw_slot["members"]
        bkw_lead_item: GazetteerVolCatalogItem = bkw_lead["item"]
        bkw_lead_sig: GazetteerVolResolvedSignal = bkw_lead["sig"]
        bkw_member_ids = tuple(r["vol_id"] for r in bkw_members)
        bkw_dec_reason = "BKW_RELAXED_RANKED" if any(r["hit"].bkw_tier > 0 for r in bkw_members) else "BKW_DIRECT_RANKED"
        bkw_entry = GazetteerVolRankedEntry(
            vol_id=bkw_lead_item.vol_id,
            gazetteer_title=bkw_lead_item.gazetteer_title,
            province_era=bkw_lead_item.province_era,
            bkw_score=float(bkw_slot["score"]),
            bkw_prob=float(bkw_probs[bkw_slot_idx]),
            bkw_sig_val=bkw_lead_sig.bkw_canon_val,
            bkw_sig_src=bkw_lead_sig.bkw_src_kind,
            bkw_fb_reason=bkw_lead_sig.bkw_fb_reason,
            bkw_dec_reason=bkw_dec_reason,
            bkw_members=bkw_member_ids,
            bkw_cluster_key=bkw_slot["cluster_key"],
            bkw_part_role=bkw_lead["role"],
            bkw_part_label=bkw_lead["role_label"],
            bkw_is_cluster_lead=True,
            bkw_slot_index=bkw_slot_idx,
            bkw_arrival_kind=bkw_slot["arrival_kind"],
            bkw_is_complete_work=bool(bkw_slot["is_complete"]),
            bkw_notice_title=bkw_slot["notice_title"],
        )
        bkw_entries.append(bkw_entry)

        bkw_slip_members: List[GazetteerVolSlipMember] = []
        for bkw_member in bkw_members:
            bkw_mitem: GazetteerVolCatalogItem = bkw_member["item"]
            bkw_slip_members.append(
                GazetteerVolSlipMember(
                    vol_id=bkw_mitem.vol_id,
                    title=bkw_mitem.gazetteer_title,
                    spec_code=bkw_mitem.gazetteer_code,
                    part_role=bkw_member["role"],
                    part_label=bkw_member["role_label"],
                    is_lead=(bkw_member["vol_id"] == bkw_lead_item.vol_id),
                    final_score=float(bkw_member["score"]),
                    matched_terms=tuple(bkw_member["hit"].bkw_matched),
                    channel_note=str(bkw_member["hit"].bkw_ch_note),
                )
            )
        bkw_slip = GazetteerVolNoticeSlip(
            bkw_slot_index=bkw_slot_idx,
            bkw_cluster_key=bkw_slot["cluster_key"],
            bkw_work_title=bkw_slot["work_title"],
            bkw_notice_title=bkw_slot["notice_title"],
            bkw_arrival_kind=bkw_slot["arrival_kind"],
            bkw_is_complete_work=bool(bkw_slot["is_complete"]),
            bkw_part_roles=tuple(bkw_slot["roles"]),
            bkw_part_labels=bkw_slot["part_labels"],
            bkw_lead_vol_id=bkw_lead_item.vol_id,
            bkw_lead_title=bkw_lead_item.gazetteer_title,
            bkw_lead_part_role=bkw_lead["role"],
            bkw_lead_part_label=bkw_lead["role_label"],
            bkw_member_count=len(bkw_members),
            bkw_member_vol_ids=bkw_member_ids,
            bkw_members=tuple(bkw_slip_members),
            bkw_quota=1,
            bkw_score=float(bkw_slot["score"]),
            bkw_prob=float(bkw_probs[bkw_slot_idx]),
            bkw_match_channels=bkw_slot["channels"],
        )
        bkw_slips.append(bkw_slip)
        # 一部志书合占一个通知位：配额按簇键计 1，零命中时本映射自然为空。
        bkw_quotas[bkw_slot["cluster_key"]] = 1

    return bkw_entries, bkw_slips, bkw_quotas


def bkw_select_entries(
    bkw_hits: Sequence[GazetteerVolRecallHit],
    bkw_imap: Dict[str, GazetteerVolCatalogItem],
    bkw_smap: Dict[str, GazetteerVolResolvedSignal],
    bkw_limit: int,
    bkw_query_text: str = "",
    bkw_query_terms: Sequence[str] = (),
    bkw_work_phrases: Optional[Dict[str, str]] = None,
) -> List[GazetteerVolRankedEntry]:
    """兼容既有调用的入口：返回按志书归并后的通知位条目。"""
    bkw_entries, _slips, _quotas = bkw_build_slot_plan(
        bkw_hits,
        bkw_imap,
        bkw_smap,
        bkw_limit,
        bkw_query_text=bkw_query_text,
        bkw_query_terms=bkw_query_terms,
        bkw_work_phrases=bkw_work_phrases,
    )
    return bkw_entries
