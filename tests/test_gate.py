"""门禁引擎单元测试：样本量、分组偏差、慢流、干净场景。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from release_gate.config import THRESHOLDS
from release_gate.gate import evaluate


def _row(run_id, req_id, grp, *, cand_correct=True, cand_lat=55.0,
         prim_correct=True, prim_lat=30.0, cand_error=None, prim_error=None):
    return {
        "run_id": run_id, "req_id": req_id, "grp": grp, "prompt": "p",
        "primary_model": "A", "candidate_model": "B",
        "primary_text": "x", "candidate_text": "y",
        "primary_correct": int(prim_correct), "candidate_correct": int(cand_correct),
        "primary_latency_ms": prim_lat, "candidate_latency_ms": cand_lat,
        "primary_error": prim_error, "candidate_error": cand_error,
    }


def _window(run_id="r1", *, b_wrong=0, b_slow=False, n_per_group=12):
    rows = []
    for i in range(n_per_group):
        rows.append(_row(run_id, f"c-a-{i}", "a"))
    for i in range(n_per_group):
        wrong = i < b_wrong
        lat = 480.0 if b_slow else 55.0
        rows.append(_row(run_id, f"c-b-{i}", "b",
                         cand_correct=not wrong, cand_lat=lat))
    return rows


class GateEngineTest(unittest.TestCase):
    def test_clean_window_approved(self):
        decision = evaluate(_window())
        self.assertEqual(decision["verdict"], "approved")
        self.assertTrue(all(c["passed"] for c in decision["checks"]))

    def test_group_bias_rejected_and_blocking_check_named(self):
        # b 组一半答案错误 -> 单组正确率与组间差值两项拦截
        decision = evaluate(_window(b_wrong=6))
        self.assertEqual(decision["verdict"], "rejected")
        failed_ids = {c["check_id"] for c in decision["checks"] if not c["passed"]}
        self.assertIn("quality_per_group", failed_ids)
        self.assertIn("quality_group_gap", failed_ids)
        # 证据里必须能看出是哪个分组拖后腿
        gap_chk = next(c for c in decision["checks"] if c["check_id"] == "quality_group_gap")
        self.assertGreater(gap_chk["evidence"]["gap"], THRESHOLDS.max_group_gap)

    def test_slow_stream_rejected_by_latency(self):
        decision = evaluate(_window(b_slow=True))
        self.assertEqual(decision["verdict"], "rejected")
        failed_ids = {c["check_id"] for c in decision["checks"] if not c["passed"]}
        self.assertIn("latency_p95_abs", failed_ids)
        self.assertIn("latency_p95_ratio", failed_ids)
        # 质量检查此时应全部通过，证明拦截确实来自延迟证据
        for cid in ("quality_overall", "quality_per_group", "quality_group_gap"):
            self.assertTrue(next(c for c in decision["checks"] if c["check_id"] == cid)["passed"])

    def test_insufficient_sample_blocks_all_ratio_checks(self):
        rows = _window(n_per_group=4)  # 总量 8 < 24
        decision = evaluate(rows)
        self.assertEqual(decision["verdict"], "rejected")
        failed = {c["check_id"] for c in decision["checks"] if not c["passed"]}
        self.assertIn("sample_total", failed)
        self.assertIn("sample_per_group", failed)
        # 样本不足时比率类检查不得误判通过
        for cid in ("quality_overall", "latency_p95_abs", "error_rate"):
            self.assertIn(cid, failed)

    def test_coverage_check(self):
        decision = evaluate(_window(), live_count=100)  # 24/100 覆盖率
        self.assertEqual(decision["verdict"], "rejected")
        cov = next(c for c in decision["checks"] if c["check_id"] == "shadow_coverage")
        self.assertFalse(cov["passed"])
        self.assertAlmostEqual(cov["evidence"]["coverage"], 0.24)

    def test_error_rate_check(self):
        rows = _window()
        for r in rows[:3]:
            r["candidate_correct"] = 0
            r["candidate_error"] = "HTTP 500"
        decision = evaluate(rows)
        err = next(c for c in decision["checks"] if c["check_id"] == "error_rate")
        self.assertFalse(err["passed"])


if __name__ == "__main__":
    unittest.main()
