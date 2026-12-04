from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class AppealLaneEvalSample:
    """签发门禁使用的申诉回归样本：同一申诉在样本时刻与分区下必须仍能召回唯一可办入口。"""

    tol_sample_id: str
    tol_query: str
    tol_eval_at: str
    tol_zone: str
    tol_must_lane_id: str
    tol_note: str = ""

    def serialize_tol_sample(self) -> Dict[str, Any]:
        return {
            "sample_id": self.tol_sample_id,
            "query": self.tol_query,
            "eval_at": self.tol_eval_at,
            "zone": self.tol_zone,
            "must_lane_id": self.tol_must_lane_id,
            "note": self.tol_note,
        }

    @staticmethod
    def tol_parse_sample(tol_doc: Dict[str, Any]) -> "AppealLaneEvalSample":
        return AppealLaneEvalSample(
            tol_sample_id=str(tol_doc.get("sample_id", "")).strip(),
            tol_query=str(tol_doc.get("query", "")).strip(),
            tol_eval_at=str(tol_doc.get("eval_at", tol_doc.get("at", ""))).strip(),
            tol_zone=str(tol_doc.get("zone", tol_doc.get("plaza_region", ""))).strip(),
            tol_must_lane_id=str(tol_doc.get("must_lane_id", tol_doc.get("lane_id", ""))).strip(),
            tol_note=str(tol_doc.get("note", "")).strip(),
        )


@dataclass(frozen=True)
class AppealLaneSampleVerdict:
    """单份申诉样本在候选目录上的召回判定，保留有序命中以比对线上线下一致性。"""

    tol_sample_id: str
    tol_must_lane_id: str
    tol_passed: bool
    tol_status: str
    tol_hit_ids: Tuple[str, ...] = field(default_factory=tuple)
    tol_reason: str = ""

    def serialize_tol_verdict(self) -> Dict[str, Any]:
        return {
            "sample_id": self.tol_sample_id,
            "must_lane_id": self.tol_must_lane_id,
            "passed": self.tol_passed,
            "status_code": self.tol_status,
            "hit_ids": list(self.tol_hit_ids),
            "reason_code": self.tol_reason,
        }

    @staticmethod
    def tol_parse_verdict(tol_doc: Dict[str, Any]) -> "AppealLaneSampleVerdict":
        return AppealLaneSampleVerdict(
            tol_sample_id=str(tol_doc.get("sample_id", "")),
            tol_must_lane_id=str(tol_doc.get("must_lane_id", "")),
            tol_passed=bool(tol_doc.get("passed", False)),
            tol_status=str(tol_doc.get("status_code", "")),
            tol_hit_ids=tuple(str(x) for x in tol_doc.get("hit_ids", [])),
            tol_reason=str(tol_doc.get("reason_code", "")),
        )


@dataclass(frozen=True)
class AppealLaneGateReport:
    """一批候选目录的签发门禁报告：任一样本丢失唯一可办入口即整体不通过。"""

    tol_batch_id: str
    tol_base_generation: int
    tol_evaluated_at: str
    tol_passed: bool
    tol_verdicts: Tuple[AppealLaneSampleVerdict, ...] = field(default_factory=tuple)

    @property
    def tol_sample_n(self) -> int:
        return len(self.tol_verdicts)

    @property
    def tol_failed_n(self) -> int:
        return sum(1 for v in self.tol_verdicts if not v.tol_passed)

    def serialize_tol_report(self) -> Dict[str, Any]:
        return {
            "batch_id": self.tol_batch_id,
            "base_generation": self.tol_base_generation,
            "evaluated_at": self.tol_evaluated_at,
            "passed": self.tol_passed,
            "sample_count": self.tol_sample_n,
            "failed_count": self.tol_failed_n,
            "verdicts": [v.serialize_tol_verdict() for v in self.tol_verdicts],
        }

    @staticmethod
    def tol_parse_report(tol_doc: Dict[str, Any]) -> "AppealLaneGateReport":
        return AppealLaneGateReport(
            tol_batch_id=str(tol_doc.get("batch_id", "")),
            tol_base_generation=int(tol_doc.get("base_generation", 0)),
            tol_evaluated_at=str(tol_doc.get("evaluated_at", "")),
            tol_passed=bool(tol_doc.get("passed", False)),
            tol_verdicts=tuple(
                AppealLaneSampleVerdict.tol_parse_verdict(v) for v in tol_doc.get("verdicts", [])
            ),
        )
