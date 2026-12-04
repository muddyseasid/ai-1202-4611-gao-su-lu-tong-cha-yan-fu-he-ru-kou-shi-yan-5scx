import json
import sqlite3
from typing import Any, Dict, List, Sequence

from tollappeal.appeal_parser.service import AppealLaneLexiconService
from tollappeal.entry_recall.service import AppealLaneRecallService
from tollappeal.lane_catalog.contracts import AppealLaneCatalogItem
from tollappeal.policy_freeze_gate.service import AppealLaneRestrictionService
from tollappeal.release_gate.contracts import (
    AppealLaneEvalSample,
    AppealLaneGateReport,
    AppealLaneSampleVerdict,
)


class AppealLaneReleaseGateService:
    """申诉样本签发门禁：复用线上同一套词典、可见性与召回服务评测候选目录。

    离线评测与线上检索共用相同服务实例与调用顺序（解析→可见性→双路召回），
    因此签发成功后同一时刻同一条件下，门禁判定与线上召回、排序保持一致。
    """

    def __init__(
        self,
        tol_conn: sqlite3.Connection,
        tol_lexicon: AppealLaneLexiconService,
        tol_restriction: AppealLaneRestrictionService,
        tol_recall: AppealLaneRecallService,
    ) -> None:
        self._tol_conn = tol_conn
        self._tol_lexicon = tol_lexicon
        self._tol_restriction = tol_restriction
        self._tol_recall = tol_recall

    def list_tol_samples(self) -> List[AppealLaneEvalSample]:
        tol_rows = self._tol_conn.execute(
            "SELECT tol_sample_id, tol_query, tol_eval_at, tol_zone, tol_must_lane_id, tol_note "
            "FROM tol_appeal_samples ORDER BY tol_sample_id ASC"
        ).fetchall()
        return [
            AppealLaneEvalSample(
                tol_sample_id=r[0],
                tol_query=r[1],
                tol_eval_at=r[2],
                tol_zone=r[3],
                tol_must_lane_id=r[4],
                tol_note=r[5],
            )
            for r in tol_rows
        ]

    def upsert_tol_sample(self, tol_payload: Dict[str, Any], tol_at: str) -> Dict[str, Any]:
        tol_sample = AppealLaneEvalSample.tol_parse_sample(tol_payload)
        if not tol_sample.tol_sample_id or not tol_sample.tol_query or not tol_sample.tol_must_lane_id:
            raise ValueError("TOL_INVALID_EVAL_SAMPLE")
        if not tol_sample.tol_eval_at:
            raise ValueError("TOL_INVALID_EVAL_SAMPLE_AT")
        with self._tol_conn:
            self._tol_conn.execute(
                "INSERT INTO tol_appeal_samples "
                "(tol_sample_id, tol_query, tol_eval_at, tol_zone, tol_must_lane_id, tol_note, tol_updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(tol_sample_id) DO UPDATE SET "
                "tol_query=excluded.tol_query, tol_eval_at=excluded.tol_eval_at, tol_zone=excluded.tol_zone, "
                "tol_must_lane_id=excluded.tol_must_lane_id, tol_note=excluded.tol_note, "
                "tol_updated_at=excluded.tol_updated_at",
                (
                    tol_sample.tol_sample_id,
                    tol_sample.tol_query,
                    tol_sample.tol_eval_at,
                    tol_sample.tol_zone,
                    tol_sample.tol_must_lane_id,
                    tol_sample.tol_note,
                    tol_at,
                ),
            )
        return {"sample_id": tol_sample.tol_sample_id, "sample_count": len(self.list_tol_samples())}

    def evaluate_tol_sample(
        self,
        tol_sample: AppealLaneEvalSample,
        tol_candidate: Sequence[AppealLaneCatalogItem],
    ) -> AppealLaneSampleVerdict:
        """按线上相同链路评测单份申诉样本：解析→可见性→双路召回，参数与时刻完全对齐。"""
        tol_parsed = self._tol_lexicon.parse_tol_request(tol_sample.tol_query, tol_sample.tol_eval_at, None)
        tol_vis = self._tol_restriction.evaluate_tol_items(tol_candidate, tol_sample.tol_eval_at, None)
        tol_rec = self._tol_recall.retrieve_tol_candidates(
            tol_parsed,
            tol_candidate,
            tol_vis,
            tol_sample.tol_zone,
        )
        tol_hits = tuple(h.lane_id for h in tol_rec.tol_hits)
        if tol_sample.tol_must_lane_id in tol_hits:
            return AppealLaneSampleVerdict(
                tol_sample_id=tol_sample.tol_sample_id,
                tol_must_lane_id=tol_sample.tol_must_lane_id,
                tol_passed=True,
                tol_status=tol_rec.tol_status,
                tol_hit_ids=tol_hits,
            )
        tol_known = {it.lane_id for it in tol_candidate}
        if tol_sample.tol_must_lane_id not in tol_known:
            tol_reason = "TOL_UNIQUE_ENTRY_REMOVED"
        elif tol_sample.tol_must_lane_id not in set(tol_vis.tol_visible_ids):
            tol_reason = "TOL_UNIQUE_ENTRY_INVISIBLE"
        elif not tol_hits:
            tol_reason = "TOL_EVAL_ZERO_HITS"
        else:
            tol_reason = "TOL_UNIQUE_ENTRY_LOST"
        return AppealLaneSampleVerdict(
            tol_sample_id=tol_sample.tol_sample_id,
            tol_must_lane_id=tol_sample.tol_must_lane_id,
            tol_passed=False,
            tol_status=tol_rec.tol_status,
            tol_hit_ids=tol_hits,
            tol_reason=tol_reason,
        )

    def evaluate_tol_candidate(
        self,
        tol_batch_id: str,
        tol_candidate: Sequence[AppealLaneCatalogItem],
        tol_base_gen: int,
        tol_at: str,
    ) -> AppealLaneGateReport:
        """对候选目录全量回放申诉样本，任一唯一可办入口丢失即判定整批不可签发。"""
        tol_verdicts = tuple(
            self.evaluate_tol_sample(tol_sample, tol_candidate) for tol_sample in self.list_tol_samples()
        )
        return AppealLaneGateReport(
            tol_batch_id=tol_batch_id,
            tol_base_generation=tol_base_gen,
            tol_evaluated_at=tol_at,
            tol_passed=all(v.tol_passed for v in tol_verdicts),
            tol_verdicts=tol_verdicts,
        )


def tol_report_to_json(tol_report: AppealLaneGateReport) -> str:
    return json.dumps(tol_report.serialize_tol_report(), ensure_ascii=False, sort_keys=True)


def tol_report_from_json(tol_blob: str) -> AppealLaneGateReport:
    return AppealLaneGateReport.tol_parse_report(json.loads(tol_blob))
