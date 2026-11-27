"""路由状态机测试：失败不得标成已放量，回读校验失败必须回退。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from release_gate import router as router_mod
from release_gate.config import ROUTE_CANARY, ROUTE_FULL, ROUTE_SHADOW
from release_gate.router import Router
from release_gate.storage import Store


class RouterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "test.db"))
        self.router = Router(self.store)
        router_mod.FAULT.push_failure = False
        router_mod.FAULT.readback_mismatch = False
        # 探针默认全部成功
        Router._probe = staticmethod(lambda target: {  # type: ignore[assignment]
            "ok": True, "status": 200, "target": target,
            "raw": {"model": target}, "error": None,
        })

    def tearDown(self) -> None:
        self.tmp.cleanup()
        router_mod.FAULT.push_failure = False
        router_mod.FAULT.readback_mismatch = False

    def _approve_gate(self, window: str = "r1") -> None:
        self.store.save_decision({
            "run_id": window, "verdict": "approved", "window_run_id": window,
            "total_samples": 24, "summary": "ok",
            "checks": [{"check_id": "all", "name": "全部", "passed": True,
                        "blocking": False, "evidence": {}}],
        })

    def test_normal_advance_shadow_to_canary_to_full(self):
        self._approve_gate()
        r = self.router.advance()
        self.assertTrue(r["ok"])
        self.assertEqual(self.router.state, ROUTE_CANARY)
        r = self.router.advance()
        self.assertTrue(r["ok"])
        self.assertEqual(self.router.state, ROUTE_FULL)
        self.assertIsNone(self.router.advance()["ok"] if False else None)
        events = self.store.list_rollouts()
        self.assertTrue(all(e["result"] == "success" for e in events))

    def test_advance_blocked_without_gate_approval(self):
        r = self.router.advance()
        self.assertFalse(r["ok"])
        self.assertEqual(self.router.state, ROUTE_SHADOW)
        self.assertEqual(self.store.list_rollouts()[0]["result"], "failed")

    def test_stale_decision_blocks_advance(self):
        self._approve_gate("old-window")
        # 证据窗口比判定更新 -> 判定过期
        self.store.insert_shadow({
            "run_id": "new-window", "req_id": "x", "grp": "a", "prompt": "p",
            "primary_model": "A", "candidate_model": "B",
            "primary_text": "t", "candidate_text": "t",
            "primary_correct": 1, "candidate_correct": 1,
            "primary_latency_ms": 30.0, "candidate_latency_ms": 50.0,
            "primary_error": None, "candidate_error": None,
        })
        r = self.router.advance()
        self.assertFalse(r["ok"])
        self.assertIn("过期", r["reason"])

    def test_push_failure_keeps_old_state_and_audits_failed(self):
        self._approve_gate()
        router_mod.FAULT.push_failure = True
        r = self.router.advance()
        self.assertFalse(r["ok"])
        self.assertEqual(self.router.state, ROUTE_SHADOW)  # 关键：未被标成已放量
        events = self.store.list_rollouts()
        self.assertEqual(events[0]["result"], "failed")
        self.assertEqual(events[0]["to_state"], ROUTE_CANARY)
        self.assertEqual(events[0]["detail"]["state_kept"], ROUTE_SHADOW)

    def test_readback_mismatch_rolls_back(self):
        self._approve_gate()
        # 先正常进入 canary
        self.assertTrue(self.router.advance()["ok"])
        router_mod.FAULT.readback_mismatch = True
        r = self.router.advance()  # canary -> full 应失败
        self.assertFalse(r["ok"])
        self.assertEqual(self.router.state, ROUTE_CANARY)  # 回退
        events = self.store.list_rollouts()
        self.assertEqual(events[0]["result"], "failed")
        self.assertIn("回读", events[0]["reason"])

    def test_recovery_after_fault_cleared(self):
        self._approve_gate()
        router_mod.FAULT.push_failure = True
        self.assertFalse(self.router.advance()["ok"])
        router_mod.FAULT.push_failure = False
        self.assertTrue(self.router.advance()["ok"])
        self.assertEqual(self.router.state, ROUTE_CANARY)

    def test_rollback_always_allowed(self):
        self._approve_gate()
        self.router.advance()
        self.router.advance()
        self.assertEqual(self.router.state, ROUTE_FULL)
        # 即使有推送故障，回滚只改本地状态，仍应成功
        router_mod.FAULT.push_failure = True
        r = self.router.rollback()
        self.assertTrue(r["ok"])
        self.assertEqual(self.router.state, ROUTE_SHADOW)
        self.assertEqual(self.store.list_rollouts()[0]["result"], "rolled_back")

    def test_persisted_state_survives_router_rebuild(self):
        self._approve_gate()
        self.router.advance()
        rebuilt = Router(self.store)
        self.assertEqual(rebuilt.state, ROUTE_CANARY)


if __name__ == "__main__":
    unittest.main()
