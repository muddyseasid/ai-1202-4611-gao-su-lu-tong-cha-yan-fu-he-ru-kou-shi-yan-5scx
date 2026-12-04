"""M8 申诉样本签发门禁单元测试（覆盖 TRAP-57 / TRAP-58 / TRAP-59）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tollappeal.db_store import TollAuditLedger
from tollappeal.seed_loader import load_tol_baseline_seed
from tollappeal.pipeline import AppealLanePipelineReleaseGateError, AppealRouterPipeline

SAFE_ROW = {
    "item_id": "TOL-1106",
    "title": "鲜活水产绿通查验复核 语音补证辅助入口",
    "zone": "华东主线",
    "code": "GRN-AQUA-D",
    "tags": ["鲜活水产绿通查验复核", "语音", "对照组", "水产"],
    "base_metric": 165.0,
    "base_score": 0.9,
    "exposure_pos": 2,
    "is_new": True,
    "window_start": "2026-01-01T00:00:00Z",
    "window_end": "2027-06-01T00:00:00Z",
}

RENAMED_ROW = {
    "item_id": "TOL-1101",
    "title": "综合费控咨询窗口 自助登记台",
    "zone": "华东主线",
    "code": "GRN-AQUA-A",
    "tags": ["综合费控咨询", "登记"],
    "base_metric": 180.0,
    "base_score": 0.91,
    "exposure_pos": 1,
    "is_new": False,
    "window_start": "2026-01-01T00:00:00Z",
    "window_end": "2027-06-01T00:00:00Z",
}

SHIFT_CUT_ROW = {
    "item_id": "TOL-1201",
    "title": "高原菌菇绿通临时查验口 移动查验车道",
    "zone": "西南山区",
    "code": "GRN-TEMP-M",
    "tags": ["高原菌菇绿通临时查验口", "临时查验口", "菌菇", "移动查验"],
    "base_metric": 240.0,
    "base_score": 0.88,
    "exposure_pos": 1,
    "is_new": True,
    "window_start": "2026-12-01T00:00:00Z",
    "window_end": "2026-12-03T00:00:00Z",
}


class TestAppealLaneReleaseGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "tollappeal_gate.sqlite3"
        self.store = TollAuditLedger(self.db_path)
        load_tol_baseline_seed(self.store.connection)
        self.pipe = AppealRouterPipeline(self.store)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_seed_samples_cover_temp_inspection_shift(self) -> None:
        """TRAP-57: 基线样本覆盖偏远站临时查验口当班时段，且基线目录全量通过门禁。"""
        samples = {s["sample_id"]: s for s in self.pipe.list_tol_eval_samples()}
        self.assertIn("APL-1002", samples)
        self.assertEqual(samples["APL-1002"]["must_lane_id"], "TOL-1201")
        self.pipe.stage_tol_catalog_batch("gate-safe-0", [SAFE_ROW], "2026-12-02T11:00:00Z")
        report = self.pipe.evaluate_tol_release_gate("gate-safe-0", "2026-12-02T11:01:00Z")
        self.assertTrue(report["passed"])
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["sample_count"], len(samples))

    def test_gate_pass_publish_applies_and_retry_idempotent(self) -> None:
        """TRAP-58: 门禁通过后签发生效；超时重试拿回原结果且同一批不新增版本。"""
        self.pipe.stage_tol_catalog_batch("gate-ok-1", [SAFE_ROW], "2026-12-02T11:00:00Z")
        pub = self.pipe.publish_tol_catalog_batch("gate-ok-1", 1, "2026-12-02T11:02:00Z")
        self.assertEqual(pub["generation"], 2)
        ids = {it["lane_id"] for it in self.pipe.list_tol_catalog_items()}
        self.assertIn("TOL-1106", ids)
        retry = self.pipe.publish_tol_catalog_batch("gate-ok-1", 1, "2026-12-02T11:03:00Z")
        self.assertEqual(retry, pub)
        self.assertEqual(self.pipe.tol_catalog.current_tol_cat_gen(), 2)
        counts = self.store.fetch_tol_counts()
        self.assertEqual(counts["publish_runs"], 1)

    def test_rename_loses_unique_entry_blocks_publish(self) -> None:
        """TRAP-57: 跟着改名入口一起发导致申诉找不到原有唯一可办入口时，整版不签发。"""
        self.pipe.stage_tol_catalog_batch("gate-rename-1", [RENAMED_ROW], "2026-12-02T11:00:00Z")
        report = self.pipe.evaluate_tol_release_gate("gate-rename-1", "2026-12-02T11:01:00Z")
        self.assertFalse(report["passed"])
        failed = [v for v in report["verdicts"] if not v["passed"]]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["sample_id"], "APL-1001")
        self.assertEqual(failed[0]["reason_code"], "TOL_UNIQUE_ENTRY_LOST")
        with self.assertRaises(AppealLanePipelineReleaseGateError):
            self.pipe.publish_tol_catalog_batch("gate-rename-1", 1, "2026-12-02T11:02:00Z")
        self.assertEqual(self.pipe.tol_catalog.current_tol_cat_gen(), 1)
        titles = {it["lane_id"]: it["title"] for it in self.pipe.list_tol_catalog_items()}
        self.assertIn("鲜活水产", titles["TOL-1101"])

    def test_temp_inspection_off_shift_blocked(self) -> None:
        """TRAP-57: 临时查验口窗口被改短赶不上当班，申诉样本判为不可见并拦截签发。"""
        self.pipe.stage_tol_catalog_batch("gate-shift-1", [SHIFT_CUT_ROW], "2026-12-02T11:00:00Z")
        report = self.pipe.evaluate_tol_release_gate("gate-shift-1", "2026-12-02T11:01:00Z")
        self.assertFalse(report["passed"])
        failed = {v["sample_id"]: v for v in report["verdicts"] if not v["passed"]}
        self.assertEqual(failed["APL-1002"]["reason_code"], "TOL_UNIQUE_ENTRY_INVISIBLE")
        with self.assertRaises(AppealLanePipelineReleaseGateError):
            self.pipe.publish_tol_catalog_batch("gate-shift-1", 1, "2026-12-02T11:02:00Z")
        self.assertEqual(self.pipe.tol_catalog.current_tol_cat_gen(), 1)

    def test_offline_eval_matches_online_recall_after_publish(self) -> None:
        """TRAP-59: 签发成功后同一时刻同一条件下，离线门禁判定与线上召回、排序一致。"""
        self.pipe.stage_tol_catalog_batch("gate-ok-2", [SAFE_ROW], "2026-12-02T11:00:00Z")
        report = self.pipe.evaluate_tol_release_gate("gate-ok-2", "2026-12-02T11:01:00Z")
        self.assertTrue(report["passed"])
        self.pipe.publish_tol_catalog_batch("gate-ok-2", 1, "2026-12-02T11:02:00Z")
        verdicts = {v["sample_id"]: v for v in report["verdicts"]}
        for sample in self.pipe.list_tol_eval_samples():
            online = self.pipe.execute_tol_query(
                query_text=sample["query"],
                at=sample["eval_at"],
                zone=sample["zone"],
            )
            online_hits = [h["lane_id"] for h in online["recall"]["hits"]]
            self.assertEqual(online_hits, verdicts[sample["sample_id"]]["hit_ids"])
            self.assertIn(sample["must_lane_id"], online_hits)

    def test_rejected_batch_retry_returns_same_report(self) -> None:
        """TRAP-58: 门禁拦截后重试同一批拿回首次拦截报告，且不消耗目录世代。"""
        self.pipe.stage_tol_catalog_batch("gate-rej-1", [RENAMED_ROW], "2026-12-02T11:00:00Z")
        with self.assertRaises(AppealLanePipelineReleaseGateError) as first:
            self.pipe.publish_tol_catalog_batch("gate-rej-1", 1, "2026-12-02T11:02:00Z")
        with self.assertRaises(AppealLanePipelineReleaseGateError) as second:
            self.pipe.publish_tol_catalog_batch("gate-rej-1", 1, "2026-12-02T11:09:00Z")
        self.assertEqual(
            first.exception.tol_report.serialize_tol_report(),
            second.exception.tol_report.serialize_tol_report(),
        )
        self.assertEqual(self.pipe.tol_catalog.current_tol_cat_gen(), 1)

    def test_restage_invalidates_prior_run(self) -> None:
        """TRAP-58: 拦截后重新暂存同批次号视为新提交，修正文案后允许重新签发。"""
        self.pipe.stage_tol_catalog_batch("gate-rej-2", [RENAMED_ROW], "2026-12-02T11:00:00Z")
        with self.assertRaises(AppealLanePipelineReleaseGateError):
            self.pipe.publish_tol_catalog_batch("gate-rej-2", 1, "2026-12-02T11:02:00Z")
        fixed = dict(RENAMED_ROW)
        fixed["title"] = "鲜活水产绿通查验复核 拍照快审入口"
        fixed["tags"] = ["鲜活水产绿通查验复核", "对照组", "快审", "水产"]
        self.pipe.stage_tol_catalog_batch("gate-rej-2", [fixed], "2026-12-02T11:10:00Z")
        pub = self.pipe.publish_tol_catalog_batch("gate-rej-2", 1, "2026-12-02T11:11:00Z")
        self.assertEqual(pub["generation"], 2)

    def test_publish_run_survives_reopen(self) -> None:
        """TRAP-58: 签发幂等台账持久化，服务重启后重试仍拿回原结果。"""
        self.pipe.stage_tol_catalog_batch("gate-ok-3", [SAFE_ROW], "2026-12-02T11:00:00Z")
        pub = self.pipe.publish_tol_catalog_batch("gate-ok-3", 1, "2026-12-02T11:02:00Z")
        self.store.close()
        reopened = TollAuditLedger(self.db_path)
        try:
            pipe2 = AppealRouterPipeline(reopened)
            retry = pipe2.publish_tol_catalog_batch("gate-ok-3", 1, "2026-12-02T11:05:00Z")
            self.assertEqual(retry, pub)
            self.assertEqual(pipe2.tol_catalog.current_tol_cat_gen(), 2)
        finally:
            reopened.close()
        self.store = TollAuditLedger(self.db_path)
        self.pipe = AppealRouterPipeline(self.store)

    def test_upsert_sample_then_gate_uses_it(self) -> None:
        """TRAP-57: 新增申诉样本即刻纳入门禁回放，唯一可办入口缺失时判不通过。"""
        self.pipe.upsert_tol_eval_sample(
            {
                "sample_id": "APL-2001",
                "query": "车厢全景 果蔬混装",
                "eval_at": "2026-12-02T10:00:00Z",
                "zone": "华中主线",
                "must_lane_id": "TOL-1103",
                "note": "华中果蔬混装唯一可办入口回归",
            },
            "2026-12-02T10:30:00Z",
        )
        removed_row = {
            "item_id": "TOL-1103",
            "title": "综合货运咨询台",
            "zone": "华中主线",
            "code": "GRN-VEG-A",
            "tags": ["综合咨询"],
            "base_metric": 195.0,
            "base_score": 0.86,
            "exposure_pos": 3,
            "is_new": False,
            "window_start": "2026-01-01T00:00:00Z",
            "window_end": "2027-06-01T00:00:00Z",
        }
        self.pipe.stage_tol_catalog_batch("gate-veg-1", [removed_row], "2026-12-02T11:00:00Z")
        report = self.pipe.evaluate_tol_release_gate("gate-veg-1", "2026-12-02T11:01:00Z")
        self.assertFalse(report["passed"])
        failed = {v["sample_id"] for v in report["verdicts"] if not v["passed"]}
        self.assertIn("APL-2001", failed)


if __name__ == "__main__":
    unittest.main()
