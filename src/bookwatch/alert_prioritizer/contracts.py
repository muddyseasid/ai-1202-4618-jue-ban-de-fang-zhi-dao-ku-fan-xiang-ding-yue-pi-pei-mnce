from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class GazetteerVolRankedEntry:
    vol_id: str
    gazetteer_title: str
    province_era: str
    bkw_score: float
    bkw_prob: float
    bkw_sig_val: float
    bkw_sig_src: str
    bkw_fb_reason: str
    bkw_dec_reason: str
    bkw_ood: bool = False
    bkw_exp_arm: str = ""
    bkw_quote: str = ""
    bkw_qstart: int = -1
    bkw_qend: int = -1
    bkw_members: Tuple[str, ...] = field(default_factory=tuple)
    # 志书通知单分组元数据：同属一部志书的卷册合占一个通知位。
    bkw_cluster_key: str = ""
    bkw_part_role: str = ""
    bkw_part_label: str = ""
    bkw_is_cluster_lead: bool = False
    bkw_slot_index: int = -1
    bkw_arrival_kind: str = ""
    bkw_is_complete_work: bool = False
    bkw_notice_title: str = ""

    def serialize_bkw_entry(self) -> Dict[str, Any]:
        bkw_out: Dict[str, Any] = {
            "vol_id": self.vol_id,
            "title": self.gazetteer_title,
            "province_era": self.province_era,
            "final_score": round(self.bkw_score, 6),
            "calibrated_prob": round(self.bkw_prob, 6),
            "signal": {
                "value": round(self.bkw_sig_val, 6),
                "unit": "grade",
                "source": self.bkw_sig_src,
                "fallback_reason": self.bkw_fb_reason,
            },
            "decision_reason": self.bkw_dec_reason,
            "ood_rejected": self.bkw_ood,
            "cluster_key": self.bkw_cluster_key,
            "part_role": self.bkw_part_role,
            "part_label": self.bkw_part_label,
            "is_cluster_lead": self.bkw_is_cluster_lead,
            "slot_index": self.bkw_slot_index,
            "arrival_kind": self.bkw_arrival_kind,
            "is_complete_work": self.bkw_is_complete_work,
            "notice_title": self.bkw_notice_title,
            "cluster_members": list(self.bkw_members) if self.bkw_members else [self.vol_id],
        }
        if self.bkw_exp_arm:
            bkw_out["assigned_arm"] = self.bkw_exp_arm
        if self.bkw_quote:
            bkw_out["citation"] = {
                "quote": self.bkw_quote,
                "start": self.bkw_qstart,
                "end": self.bkw_qend,
            }
        return bkw_out


@dataclass(frozen=True)
class GazetteerVolSlipMember:
    """通知单内单个卷册成员（正文 / 舆图 / 补遗等）。"""

    vol_id: str
    title: str
    spec_code: str
    part_role: str
    part_label: str
    is_lead: bool
    final_score: float
    matched_terms: Tuple[str, ...] = field(default_factory=tuple)
    channel_note: str = ""

    def serialize_bkw_slip_member(self) -> Dict[str, Any]:
        return {
            "vol_id": self.vol_id,
            "title": self.title,
            "spec_code": self.spec_code,
            "part_role": self.part_role,
            "part_label": self.part_label,
            "is_lead": self.is_lead,
            "final_score": round(self.final_score, 6),
            "matched_terms": list(self.matched_terms),
            "channel_note": self.channel_note,
        }


@dataclass(frozen=True)
class GazetteerVolNoticeSlip:
    """按志书排列的一张到馆通知单：一部志书（含正文/舆图/补遗等卷册）合占一个通知位。"""

    bkw_slot_index: int
    bkw_cluster_key: str
    bkw_work_title: str
    bkw_notice_title: str
    bkw_arrival_kind: str
    bkw_is_complete_work: bool
    bkw_part_roles: Tuple[str, ...]
    bkw_part_labels: Tuple[str, ...]
    bkw_lead_vol_id: str
    bkw_lead_title: str
    bkw_lead_part_role: str
    bkw_lead_part_label: str
    bkw_member_count: int
    bkw_member_vol_ids: Tuple[str, ...]
    bkw_members: Tuple[GazetteerVolSlipMember, ...]
    bkw_quota: int
    bkw_score: float
    bkw_prob: float
    bkw_match_channels: Tuple[str, ...] = field(default_factory=tuple)

    def serialize_bkw_notice_slip(self) -> Dict[str, Any]:
        return {
            "slot_index": self.bkw_slot_index,
            "cluster_key": self.bkw_cluster_key,
            "work_title": self.bkw_work_title,
            "notice_title": self.bkw_notice_title,
            "arrival_kind": self.bkw_arrival_kind,
            "is_complete_work": self.bkw_is_complete_work,
            "part_roles": list(self.bkw_part_roles),
            "part_labels": list(self.bkw_part_labels),
            "lead_vol_id": self.bkw_lead_vol_id,
            "lead_title": self.bkw_lead_title,
            "lead_part_role": self.bkw_lead_part_role,
            "lead_part_label": self.bkw_lead_part_label,
            "member_count": self.bkw_member_count,
            "member_vol_ids": list(self.bkw_member_vol_ids),
            "members": [m.serialize_bkw_slip_member() for m in self.bkw_members],
            "quota": self.bkw_quota,
            "final_score": round(self.bkw_score, 6),
            "calibrated_prob": round(self.bkw_prob, 6),
            "match_channels": list(self.bkw_match_channels),
        }


@dataclass(frozen=True)
class GazetteerVolRankingPlan:
    bkw_outcome_code: str
    bkw_entries: Tuple[GazetteerVolRankedEntry, ...] = field(default_factory=tuple)
    bkw_quotas: Dict[str, int] = field(default_factory=dict)
    bkw_exp_arm: str = ""
    bkw_tripped: bool = False
    bkw_trip_msg: str = ""
    bkw_answer: str = ""
    bkw_slips: Tuple[GazetteerVolNoticeSlip, ...] = field(default_factory=tuple)

    def serialize_bkw_plan(self) -> Dict[str, Any]:
        return {
            "outcome_code": self.bkw_outcome_code,
            "matched_alerts": [e.serialize_bkw_entry() for e in self.bkw_entries],
            "notification_slips": [s.serialize_bkw_notice_slip() for s in self.bkw_slips],
            "quota_allocation": dict(self.bkw_quotas),
            "experiment_arm": self.bkw_exp_arm,
            "breaker_tripped": self.bkw_tripped,
            "breaker_reason": self.bkw_trip_msg,
            "grounded_answer": self.bkw_answer,
        }
