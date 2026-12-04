import json
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

from tollappeal.lane_catalog.contracts import AppealLaneCatalogItem, AppealLaneEditionRecord, AppealLaneStageSummary
from tollappeal.lane_catalog.entry_editions import (
    tol_deserialize_catalog,
    tol_serialize_catalog,
    tol_validate_stage_rows,
)
from tollappeal.release_gate.contracts import AppealLaneGateReport
from tollappeal.release_gate.service import tol_report_from_json, tol_report_to_json


class AppealLaneCatalogConflictError(RuntimeError):
    pass


class AppealLaneReleaseGateError(RuntimeError):
    """签发门禁拦截：申诉样本在候选目录中丢失原有唯一可办入口，整批不予签发。"""

    def __init__(self, tol_report: AppealLaneGateReport) -> None:
        super().__init__(
            f"TOL_RELEASE_GATE_BLOCKED: batch={tol_report.tol_batch_id} "
            f"failed={tol_report.tol_failed_n}/{tol_report.tol_sample_n}"
        )
        self.tol_report = tol_report


class AppealLaneCatalogService:
    def __init__(self, tol_conn: sqlite3.Connection) -> None:
        self._tol_conn = tol_conn

    def current_tol_cat_gen(self) -> int:
        tol_row = self._tol_conn.execute(
            "SELECT tol_generation FROM tol_edition_ledger WHERE tol_domain_slot = ?",
            ("catalog",),
        ).fetchone()
        return int(tol_row[0]) if tol_row else 1

    def list_tol_items(self) -> List[AppealLaneCatalogItem]:
        tol_rows = self._tol_conn.execute(
            "SELECT lane_id, appeal_title, plaza_region, appeal_code, appeal_tags_json, pass_latency_ms, "
            "tol_base_score, appeal_exp_pos, appeal_is_new, tol_win_start, tol_win_end, appeal_meta_json "
            "FROM tol_active_appeals ORDER BY lane_id ASC"
        ).fetchall()
        return [
            AppealLaneCatalogItem(
                lane_id=r[0],
                appeal_title=r[1],
                plaza_region=r[2],
                appeal_code=r[3],
                tol_tags=tuple(json.loads(r[4])),
                pass_latency_ms=float(r[5]),
                tol_base_score=float(r[6]),
                appeal_exp_pos=int(r[7]),
                appeal_is_new=bool(r[8]),
                tol_win_start=r[9],
                tol_win_end=r[10],
                tol_meta=json.loads(r[11]),
            )
            for r in tol_rows
        ]

    def stage_tol_batch(self, tol_batch_id: str, tol_rows: Sequence[Dict[str, Any]], tol_at: str) -> AppealLaneStageSummary:
        tol_bid = tol_batch_id.strip()
        if not tol_bid:
            raise ValueError("TOL_EMPTY_BATCH_ID")
        tol_ok, tol_bad = tol_validate_stage_rows(tol_rows)
        with self._tol_conn:
            self._tol_conn.execute("DELETE FROM tol_staged_appeals WHERE tol_batch_id = ?", (tol_bid,))
            # 重新暂存视为新提交：作废旧批次的签发幂等记录，允许重新评测与签发
            self._tol_conn.execute("DELETE FROM tol_publish_runs WHERE tol_batch_id = ?", (tol_bid,))
            for lane_entry in tol_ok:
                self._tol_conn.execute(
                    "INSERT INTO tol_staged_appeals (tol_batch_id, lane_id, tol_snapshot_json, tol_updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (tol_bid, lane_entry.lane_id, json.dumps(lane_entry.serialize_tol_item(), ensure_ascii=False), tol_at),
                )
        return AppealLaneStageSummary(tol_batch_id=tol_bid, tol_accepted_n=len(tol_ok), tol_rejected_rows=tuple(tol_bad))

    def _save_tol_snapshot(self, tol_gen: int, tol_act: str, tol_at: str) -> AppealLaneEditionRecord:
        tol_cur = self.list_tol_items()
        tol_blob = tol_serialize_catalog(tol_cur)
        self._tol_conn.execute(
            "INSERT OR REPLACE INTO tol_catalog_snapshots (tol_generation, tol_source_action, tol_updated_at, tol_snapshot_json) "
            "VALUES (?, ?, ?, ?)",
            (tol_gen, tol_act, tol_at, tol_blob),
        )
        return AppealLaneEditionRecord(tol_generation=tol_gen, tol_item_n=len(tol_cur), tol_source_action=tol_act, tol_pub_at=tol_at)

    def _upsert_tol_row(self, lane_entry: AppealLaneCatalogItem) -> None:
        self._tol_conn.execute(
            "INSERT INTO tol_active_appeals "
            "(lane_id, appeal_title, plaza_region, appeal_code, appeal_tags_json, pass_latency_ms, "
            "tol_base_score, appeal_exp_pos, appeal_is_new, tol_win_start, tol_win_end, appeal_meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(lane_id) DO UPDATE SET "
            "appeal_title=excluded.appeal_title, plaza_region=excluded.plaza_region, appeal_code=excluded.appeal_code, "
            "appeal_tags_json=excluded.appeal_tags_json, pass_latency_ms=excluded.pass_latency_ms, "
            "tol_base_score=excluded.tol_base_score, appeal_exp_pos=excluded.appeal_exp_pos, "
            "appeal_is_new=excluded.appeal_is_new, tol_win_start=excluded.tol_win_start, "
            "tol_win_end=excluded.tol_win_end, appeal_meta_json=excluded.appeal_meta_json",
            (
                lane_entry.lane_id,
                lane_entry.appeal_title,
                lane_entry.plaza_region,
                lane_entry.appeal_code,
                json.dumps(list(lane_entry.tol_tags), ensure_ascii=False),
                lane_entry.pass_latency_ms,
                lane_entry.tol_base_score,
                lane_entry.appeal_exp_pos,
                1 if lane_entry.appeal_is_new else 0,
                lane_entry.tol_win_start,
                lane_entry.tol_win_end,
                json.dumps(lane_entry.tol_meta, ensure_ascii=False),
            ),
        )

    def load_tol_staged_items(self, tol_batch_id: str) -> List[AppealLaneCatalogItem]:
        tol_staged = self._tol_conn.execute(
            "SELECT tol_snapshot_json FROM tol_staged_appeals WHERE tol_batch_id = ? ORDER BY lane_id ASC",
            (tol_batch_id,),
        ).fetchall()
        if not tol_staged:
            raise ValueError(f"TOL_EMPTY_STAGE_BATCH: {tol_batch_id}")
        return [tol_deserialize_catalog("[" + tol_pstr + "]")[0] for (tol_pstr,) in tol_staged]

    def preview_tol_candidate(self, tol_staged_entries: Sequence[AppealLaneCatalogItem]) -> List[AppealLaneCatalogItem]:
        """按签发时的 upsert 语义把暂存行叠加到在线目录，得到与签发后完全一致的候选目录。"""
        tol_map = {it.lane_id: it for it in self.list_tol_items()}
        for lane_entry in tol_staged_entries:
            tol_map[lane_entry.lane_id] = lane_entry
        return [tol_map[lane_key] for lane_key in sorted(tol_map)]

    def _load_tol_publish_run(self, tol_batch_id: str) -> Optional[Tuple[str, Any]]:
        tol_row = self._tol_conn.execute(
            "SELECT tol_status, tol_result_json FROM tol_publish_runs WHERE tol_batch_id = ?",
            (tol_batch_id,),
        ).fetchone()
        if tol_row is None:
            return None
        tol_doc = json.loads(tol_row[1])
        if str(tol_row[0]) == "published":
            tol_ed = tol_doc["edition"]
            return (
                "published",
                AppealLaneEditionRecord(
                    tol_generation=int(tol_ed["generation"]),
                    tol_item_n=int(tol_ed["item_count"]),
                    tol_source_action=str(tol_ed["source_action"]),
                    tol_pub_at=str(tol_ed["published_at"]),
                ),
            )
        return ("rejected", tol_report_from_json(json.dumps(tol_doc["gate"])))

    def _save_tol_publish_run(self, tol_batch_id: str, tol_status: str, tol_result: Dict[str, Any], tol_at: str) -> None:
        self._tol_conn.execute(
            "INSERT INTO tol_publish_runs (tol_batch_id, tol_status, tol_result_json, tol_created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(tol_batch_id) DO UPDATE SET tol_status=excluded.tol_status, "
            "tol_result_json=excluded.tol_result_json, tol_created_at=excluded.tol_created_at",
            (tol_batch_id, tol_status, json.dumps(tol_result, ensure_ascii=False, sort_keys=True), tol_at),
        )

    def publish_tol_batch(
        self,
        tol_batch_id: str,
        tol_exp_gen: int,
        tol_at: str,
        tol_gate: Any = None,
    ) -> AppealLaneEditionRecord:
        # 签发超时重试：同一批次已落定（无论签发或门禁拦截）时直接回放原结果，不新增版本
        tol_prior = self._load_tol_publish_run(tol_batch_id)
        if tol_prior is not None:
            if tol_prior[0] == "published":
                return tol_prior[1]
            raise AppealLaneReleaseGateError(tol_prior[1])
        tol_live = self.current_tol_cat_gen()
        if int(tol_exp_gen) != tol_live:
            raise AppealLaneCatalogConflictError(f"TOL_STALE_GENERATION: expected={tol_exp_gen} live={tol_live}")
        tol_entries = self.load_tol_staged_items(tol_batch_id)
        tol_gate_report: Optional[AppealLaneGateReport] = None
        if tol_gate is not None:
            tol_candidate = self.preview_tol_candidate(tol_entries)
            tol_gate_report = tol_gate.evaluate_tol_candidate(tol_batch_id, tol_candidate, tol_live, tol_at)
            if not tol_gate_report.tol_passed:
                with self._tol_conn:
                    self._save_tol_publish_run(
                        tol_batch_id,
                        "rejected",
                        {"gate": json.loads(tol_report_to_json(tol_gate_report))},
                        tol_at,
                    )
                raise AppealLaneReleaseGateError(tol_gate_report)
        with self._tol_conn:
            tol_has = self._tol_conn.execute("SELECT 1 FROM tol_catalog_snapshots WHERE tol_generation = ?", (tol_live,)).fetchone()
            if tol_has is None:
                self._save_tol_snapshot(tol_live, "baseline", tol_at)
            for lane_entry in tol_entries:
                self._upsert_tol_row(lane_entry)
            self._tol_conn.execute("DELETE FROM tol_staged_appeals WHERE tol_batch_id = ?", (tol_batch_id,))
            tol_next = tol_live + 1
            self._tol_conn.execute(
                "UPDATE tol_edition_ledger SET tol_generation = ?, tol_updated_at = ? WHERE tol_domain_slot = ?",
                (tol_next, tol_at, "catalog"),
            )
            tol_record = self._save_tol_snapshot(tol_next, f"publish:{tol_batch_id}", tol_at)
            tol_run_doc: Dict[str, Any] = {"edition": tol_record.serialize_tol_edition()}
            if tol_gate_report is not None:
                tol_run_doc["gate"] = json.loads(tol_report_to_json(tol_gate_report))
            self._save_tol_publish_run(tol_batch_id, "published", tol_run_doc, tol_at)
            return tol_record

    def restore_tol_generation(self, tol_target_gen: int, tol_exp_gen: int, tol_at: str) -> AppealLaneEditionRecord:
        tol_live = self.current_tol_cat_gen()
        if int(tol_exp_gen) != tol_live:
            raise AppealLaneCatalogConflictError(f"TOL_STALE_GENERATION: expected={tol_exp_gen} live={tol_live}")
        tol_snap = self._tol_conn.execute(
            "SELECT tol_snapshot_json FROM tol_catalog_snapshots WHERE tol_generation = ?",
            (int(tol_target_gen),),
        ).fetchone()
        if tol_snap is None:
            raise ValueError(f"TOL_UNKNOWN_SNAPSHOT: {tol_target_gen}")
        lane_entries = tol_deserialize_catalog(tol_snap[0])
        with self._tol_conn:
            self._tol_conn.execute("DELETE FROM tol_active_appeals")
            for lane_entry in lane_entries:
                self._upsert_tol_row(lane_entry)
            tol_next = tol_live + 1
            self._tol_conn.execute(
                "UPDATE tol_edition_ledger SET tol_generation = ?, tol_updated_at = ? WHERE tol_domain_slot = ?",
                (tol_next, tol_at, "catalog"),
            )
            return self._save_tol_snapshot(tol_next, f"restore:{tol_target_gen}", tol_at)
