"""到库检索“按志书排列的通知单”专项测试。

覆盖业务约定：
- 同批松江府志正文/舆图/补遗同属一部志书，合占一个通知位；
- 舆图意图查询领头舆图册，书名查询领头正文册，并明示全本/附件构成；
- 正文词路未命中时，订阅标签对得上的新到附册仍经标签通道召回（冷启动不误杀）；
- 指定省域朝代零命中时通知配额留空，不拿外省异代卷册补位。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from bookwatch.db_store import ArchiveWatchLedger
from bookwatch.seed_loader import load_bkw_baseline_seed
from bookwatch.pipeline import ArrivalMatchPipeline
from bookwatch.request_parser.service import GazetteerVolLexiconService
from bookwatch.arrival_catalog.contracts import GazetteerVolCatalogItem
from bookwatch.copyright_gate.service import GazetteerVolRestrictionService
from bookwatch.reverse_matcher.service import GazetteerVolRecallService


_SONGJIANG_TRIO = {"BKW-1801", "BKW-1802", "BKW-1806"}


class TestGazetteerNoticeSlipScenario(unittest.TestCase):
    """基线种子已含松江府志正文(BKW-1801)、舆图(BKW-1802)、补遗(BKW-1806)。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ArchiveWatchLedger(Path(self._tmp.name) / "bookwatch_notice.sqlite3")
        load_bkw_baseline_seed(self.store.connection)
        self.pipe = ArrivalMatchPipeline(self.store)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _query(self, text: str, zone: str = "江南民国", limit: int = 5) -> Dict[str, Any]:
        return self.pipe.execute_bkw_query(
            query_text=text,
            at="2026-12-02T10:00:00Z",
            zone=zone,
            limit=limit,
        )

    def test_atlas_waiter_query_leads_with_atlas_and_one_slot(self) -> None:
        """专等舆图的查询：松江志书只占一个通知位，领头册必须是舆图卷。"""
        qr = self._query("民国松江府志 舆图")
        self.assertEqual(qr["outcome_code"], "BKW_OK")
        self.assertEqual(len(qr["matched_alerts"]), 1)
        alert = qr["matched_alerts"][0]
        self.assertEqual(alert["vol_id"], "BKW-1802")
        self.assertEqual(alert["part_role"], "atlas")
        self.assertEqual(alert["part_label"], "舆图")
        self.assertTrue(alert["is_cluster_lead"])
        self.assertEqual(set(alert["cluster_members"]), _SONGJIANG_TRIO)

        slips = qr["notification_slips"]
        self.assertEqual(len(slips), 1)
        slip = slips[0]
        self.assertEqual(slip["lead_vol_id"], "BKW-1802")
        self.assertEqual(slip["lead_part_role"], "atlas")
        self.assertEqual(slip["slot_index"], 0)
        self.assertEqual(slip["member_count"], 3)
        self.assertEqual(slip["member_vol_ids"], ["BKW-1801", "BKW-1802", "BKW-1806"])
        self.assertEqual(slip["part_labels"], ["正文", "舆图", "补遗"])
        self.assertEqual(slip["arrival_kind"], "complete_set")
        self.assertTrue(slip["is_complete_work"])
        self.assertEqual(slip["quota"], 1)
        # 通知单文案必须让只记得书名的人看出这是全本且含舆图/补遗。
        self.assertIn("全本", slip["notice_title"])
        self.assertIn("舆图", slip["notice_title"])
        self.assertIn("补遗", slip["notice_title"])
        self.assertIn("1 个通知位", slip["notice_title"])
        # 配额按志书位计：一个簇一个配额单位。
        self.assertEqual(sum(qr["quota_allocation"].values()), len(qr["matched_alerts"]))
        self.assertEqual(list(qr["quota_allocation"].values()), [1])
        # 回执绑定同书全部卷册。
        self.assertEqual(set(qr["receipt"]["item_ids"]), _SONGJIANG_TRIO)

    def test_title_only_query_leads_with_main_text_and_reports_complete(self) -> None:
        """只记得书名的查询：正文册领头，通知单明示到的是含附件的全本。"""
        qr = self._query("民国松江府志")
        self.assertEqual(len(qr["matched_alerts"]), 1)
        alert = qr["matched_alerts"][0]
        self.assertEqual(alert["vol_id"], "BKW-1801")
        self.assertEqual(alert["part_role"], "main_text")
        self.assertEqual(alert["arrival_kind"], "complete_set")
        self.assertTrue(alert["is_complete_work"])
        self.assertIn("全本", alert["notice_title"])
        slip = qr["notification_slips"][0]
        self.assertEqual(slip["lead_vol_id"], "BKW-1801")
        self.assertEqual(slip["arrival_kind"], "complete_set")
        self.assertTrue(slip["is_complete_work"])
        member_roles = {m["vol_id"]: m["part_role"] for m in slip["members"]}
        self.assertEqual(member_roles["BKW-1801"], "main_text")
        self.assertEqual(member_roles["BKW-1802"], "atlas")
        self.assertEqual(member_roles["BKW-1806"], "supplement")
        leads = [m["vol_id"] for m in slip["members"] if m["is_lead"]]
        self.assertEqual(leads, ["BKW-1801"])

    def test_supplement_intent_leads_supplement_volume(self) -> None:
        """专等补遗的查询领头补遗附册。"""
        qr = self._query("民国松江府志 补遗")
        self.assertEqual(len(qr["matched_alerts"]), 1)
        self.assertEqual(qr["matched_alerts"][0]["vol_id"], "BKW-1806")
        self.assertEqual(qr["matched_alerts"][0]["part_role"], "supplement")
        self.assertEqual(qr["notification_slips"][0]["lead_vol_id"], "BKW-1806")

    def test_limit_caps_slots_not_members(self) -> None:
        """limit 限制通知位数；单个志书位的成员不被截断。"""
        qr = self._query("民国松江府志 舆图", limit=1)
        self.assertEqual(len(qr["matched_alerts"]), 1)
        self.assertEqual(len(qr["notification_slips"][0]["member_vol_ids"]), 3)

    def test_zero_zone_hit_holds_quota_empty_without_cross_zone_fill(self) -> None:
        """指定省域朝代无命中：配额留空，不得用外省异代卷册补位。"""
        # 皖南清末只有徽州志，与松江舆图查询无任何命中。
        qr = self._query("民国松江府志 舆图", zone="皖南清末")
        self.assertEqual(qr["matched_alerts"], [])
        self.assertEqual(qr["notification_slips"], [])
        self.assertEqual(qr["quota_allocation"], {})
        self.assertEqual(qr["recall"]["hits"], [])
        self.assertIn(
            "bkw:zone_strict_empty_quota_held_no_cross_zone_backfill",
            qr["recall"]["relaxation_trace"],
        )

    def test_foreign_zone_jiaxing_query_not_backfilled_in_jiangnan(self) -> None:
        """经典补位陷阱：江南分区查嘉兴府志，嘉兴卷属浙北清中，不得跨区补位。"""
        qr = self._query("乾隆嘉兴府志", zone="江南民国")
        self.assertEqual(qr["matched_alerts"], [])
        self.assertEqual(qr["notification_slips"], [])
        self.assertEqual(qr["quota_allocation"], {})
        hit_ids = {h["vol_id"] for h in qr["recall"]["hits"]}
        self.assertNotIn("BKW-1805", hit_ids)
        # 同查询在正确分区仍可命中，证明不是查询本身无结果。
        ctrl = self._query("乾隆嘉兴府志", zone="浙北清中")
        self.assertGreaterEqual(len(ctrl["matched_alerts"]), 1)
        self.assertEqual(ctrl["matched_alerts"][0]["vol_id"], "BKW-1805")
        self.assertEqual(list(ctrl["quota_allocation"].values()), [1])


class TestColdStartSubscriptionTagRecall(unittest.TestCase):
    """正文词路零命中时，订阅标签对齐的新到附册仍须召回。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ArchiveWatchLedger(Path(self._tmp.name) / "bookwatch_cold.sqlite3")
        load_bkw_baseline_seed(self.store.connection)
        self.lex = GazetteerVolLexiconService(self.store.connection)
        self.rest = GazetteerVolRestrictionService(self.store.connection)
        self.recall = GazetteerVolRecallService()

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_tag_channel_recalls_zero_lexical_attachment(self) -> None:
        cold = GazetteerVolCatalogItem(
            vol_id="BKW-COLD-01",
            gazetteer_title="冷启动新到附册",
            province_era="江南民国",
            gazetteer_code="GAZ-COLD-01",
            bkw_tags=("特藏",),
            preservation_grade=8.0,
            bkw_base_score=0.8,
            gazetteer_exp_pos=1,
            gazetteer_is_new=True,
            bkw_win_start="2026-01-01T00:00:00Z",
            bkw_win_end="2027-06-01T00:00:00Z",
            bkw_meta={"subscription_tags": ["松江府志", "舆图"], "subscribers": ["reader-qian"]},
        )
        parsed = self.lex.parse_bkw_request("松江府志 舆图", "2026-12-02T10:00:00Z")
        vis = self.rest.evaluate_bkw_items([cold], "2026-12-02T10:00:00Z", None)
        res = self.recall.retrieve_bkw_candidates(parsed, [cold], vis, "江南民国")
        tag_hits = [h for h in res.bkw_hits if h.vol_id == "BKW-COLD-01"]
        self.assertEqual(len(tag_hits), 1)
        hit = tag_hits[0]
        self.assertEqual(hit.bkw_bm25, 0.0)
        self.assertIn("tag", hit.bkw_ch_note)
        self.assertIn("舆图", hit.bkw_matched)
        self.assertTrue(any("subscription_tag_only_attachments_recalled" in t for t in res.bkw_trace))

    def test_published_tagged_attachment_survives_cold_start_pipeline(self) -> None:
        """经暂存发布的新附册仅凭订阅标签即可进入通知单。"""
        pipe = ArrivalMatchPipeline(self.store)
        rows = [
            {
                "item_id": "BKW-COLD-02",
                "title": "新到舆图附册",
                "zone": "江南民国",
                "code": "GAZ-SJ-COLDMAP",
                "tags": ["特藏"],
                "subscription_tags": ["民国松江府志", "舆图"],
                "subscribers": ["reader-qian"],
                "base_metric": 8.2,
                "base_score": 0.88,
                "exposure_pos": 3,
                "is_new": True,
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            }
        ]
        staged = pipe.stage_bkw_catalog_batch("cold-batch-01", rows, "2026-12-02T11:00:00Z")
        self.assertEqual(staged["accepted_count"], 1)
        pub = pipe.publish_bkw_catalog_batch("cold-batch-01", 1, "2026-12-02T11:01:00Z")
        self.assertEqual(pub["generation"], 2)
        qr = pipe.execute_bkw_query(
            query_text="民国松江府志 舆图",
            at="2026-12-02T10:00:00Z",
            zone="江南民国",
        )
        all_member_ids = {mid for slip in qr["notification_slips"] for mid in slip["member_vol_ids"]}
        self.assertIn("BKW-COLD-02", all_member_ids)
        recall_ids = {h["vol_id"] for h in qr["recall"]["hits"]}
        self.assertIn("BKW-COLD-02", recall_ids)


class TestSameBatchThreeVolumeArrival(unittest.TestCase):
    """最小种子 + 单批次发布正文/舆图/补遗三册，验证同批到库的通知单形态。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.seed_path = Path(self._tmp.name) / "mini_seed.json"
        self.seed_path.write_text(
            json.dumps(
                {
                    "service": "bookwatch",
                    "seeded_at": "2026-12-01T00:00:00Z",
                    "lexicon": [
                        {
                            "rule_id": "M-01",
                            "source": "松江府志",
                            "canonical": "松江府志",
                            "priority": 20,
                            "equiv_group": "gaz-songjiang-mini",
                            "eff_start": "2026-01-01T00:00:00Z",
                            "eff_end": "2027-01-01T00:00:00Z",
                        }
                    ],
                    "items": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.store = ArchiveWatchLedger(Path(self._tmp.name) / "mini.sqlite3")
        load_bkw_baseline_seed(self.store.connection, seed_path=self.seed_path)
        self.pipe = ArrivalMatchPipeline(self.store)
        self.rows: List[Dict[str, Any]] = [
            {
                "item_id": "BKW-3001",
                "title": "松江府志 正文 卷一至卷十二",
                "zone": "江南民国",
                "code": "GAZ-SJ-ZW",
                "tags": ["松江府志", "正文"],
                "base_metric": 8.8,
                "base_score": 0.93,
                "exposure_pos": 1,
                "is_new": True,
                "subscribers": ["reader-wu"],
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            },
            {
                "item_id": "BKW-3002",
                "title": "松江府志 舆图图册",
                "zone": "江南民国",
                "code": "GAZ-SJ-YT",
                "tags": ["松江府志", "舆图"],
                "base_metric": 9.1,
                "base_score": 0.9,
                "exposure_pos": 2,
                "is_new": True,
                "subscribers": ["reader-qian"],
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            },
            {
                "item_id": "BKW-3003",
                "title": "松江府志 补遗",
                "zone": "江南民国",
                "code": "GAZ-SJ-BY",
                "tags": ["松江府志", "补遗"],
                "base_metric": 9.0,
                "base_score": 0.91,
                "exposure_pos": 2,
                "is_new": True,
                "subscribers": ["reader-lin"],
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            },
        ]
        self.pipe.stage_bkw_catalog_batch("songjiang-batch-001", self.rows, "2026-12-02T11:00:00Z")
        self.pipe.publish_bkw_catalog_batch("songjiang-batch-001", 1, "2026-12-02T11:02:00Z")

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_batch_three_volumes_issue_one_gazetteer_slip(self) -> None:
        qr = self.pipe.execute_bkw_query(
            query_text="松江府志 舆图",
            at="2026-12-02T10:00:00Z",
            zone="江南民国",
        )
        self.assertEqual(len(qr["matched_alerts"]), 1)
        slip = qr["notification_slips"][0]
        self.assertEqual(slip["member_vol_ids"], ["BKW-3001", "BKW-3002", "BKW-3003"])
        self.assertEqual(slip["lead_vol_id"], "BKW-3002")
        self.assertEqual(slip["lead_part_label"], "舆图")
        self.assertEqual(slip["part_labels"], ["正文", "舆图", "补遗"])
        self.assertEqual(slip["arrival_kind"], "complete_set")
        self.assertTrue(slip["is_complete_work"])
        self.assertEqual(qr["quota_allocation"], {"gaz-songjiang-mini": 1})
        # 回执覆盖三册。
        self.assertEqual(set(qr["receipt"]["item_ids"]), {"BKW-3001", "BKW-3002", "BKW-3003"})

    def test_title_only_batch_lead_is_main_text(self) -> None:
        qr = self.pipe.execute_bkw_query(
            query_text="松江府志",
            at="2026-12-02T10:00:00Z",
            zone="江南民国",
        )
        self.assertEqual(len(qr["matched_alerts"]), 1)
        self.assertEqual(qr["matched_alerts"][0]["vol_id"], "BKW-3001")
        slip = qr["notification_slips"][0]
        self.assertEqual(slip["lead_vol_id"], "BKW-3001")
        self.assertIn("全本", slip["notice_title"])


class TestAttachmentOnlyBatchLabel(unittest.TestCase):
    """同批只有舆图+补遗、没有正文时，通知单必须明示“仅附件、未见正文全本”。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.seed_path = Path(self._tmp.name) / "attach_seed.json"
        self.seed_path.write_text(
            json.dumps(
                {
                    "service": "bookwatch",
                    "seeded_at": "2026-12-01T00:00:00Z",
                    "lexicon": [
                        {
                            "rule_id": "A-01",
                            "source": "松江府志",
                            "canonical": "松江府志",
                            "priority": 20,
                            "equiv_group": "gaz-songjiang-attach",
                            "eff_start": "2026-01-01T00:00:00Z",
                            "eff_end": "2027-01-01T00:00:00Z",
                        }
                    ],
                    "items": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.store = ArchiveWatchLedger(Path(self._tmp.name) / "attach.sqlite3")
        load_bkw_baseline_seed(self.store.connection, seed_path=self.seed_path)
        self.pipe = ArrivalMatchPipeline(self.store)
        rows = [
            {
                "item_id": "BKW-4002",
                "title": "松江府志 舆图折页",
                "zone": "江南民国",
                "code": "GAZ-SJ-ATLAS2",
                "tags": ["松江府志", "舆图"],
                "base_metric": 9.1,
                "base_score": 0.9,
                "exposure_pos": 2,
                "is_new": True,
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            },
            {
                "item_id": "BKW-4003",
                "title": "松江府志 补遗",
                "zone": "江南民国",
                "code": "GAZ-SJ-SUPP2",
                "tags": ["松江府志", "补遗"],
                "base_metric": 9.0,
                "base_score": 0.91,
                "exposure_pos": 2,
                "is_new": True,
                "window_start": "2026-01-01T00:00:00Z",
                "window_end": "2027-06-01T00:00:00Z",
            },
        ]
        self.pipe.stage_bkw_catalog_batch("attach-batch", rows, "2026-12-02T11:00:00Z")
        self.pipe.publish_bkw_catalog_batch("attach-batch", 1, "2026-12-02T11:02:00Z")

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_attachment_only_slip_is_labeled(self) -> None:
        qr = self.pipe.execute_bkw_query(
            query_text="松江府志 舆图",
            at="2026-12-02T10:00:00Z",
            zone="江南民国",
        )
        self.assertEqual(len(qr["notification_slips"]), 1)
        slip = qr["notification_slips"][0]
        self.assertEqual(set(slip["member_vol_ids"]), {"BKW-4002", "BKW-4003"})
        self.assertEqual(slip["arrival_kind"], "attachments_only")
        self.assertFalse(slip["is_complete_work"])
        self.assertEqual(slip["lead_vol_id"], "BKW-4002")
        self.assertEqual(slip["lead_part_label"], "舆图")
        self.assertIn("附件", slip["notice_title"])
        self.assertIn("未见正文全本", slip["notice_title"])
        self.assertEqual(qr["quota_allocation"], {"gaz-songjiang-attach": 1})


if __name__ == "__main__":
    unittest.main()
