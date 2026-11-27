"""端到端测试：真实启动三个 HTTP 服务，走完整的回放→门禁→放量/拦截链路。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from release_gate import app as app_mod
from release_gate.config import GATEWAY_PORT, MODEL_A_PORT, MODEL_B_PORT
from release_gate.model_server import make_server


def _api(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{GATEWAY_PORT}{path}", method=method,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class EndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = os.path.join(cls.tmp.name, "e2e.db")
        app_mod.STATE = None
        app_mod.Store = lambda *a, **k: _store_factory(cls.db)  # type: ignore[assignment]

        cls.model_a = make_server(MODEL_A_PORT, "A")
        cls.model_b = make_server(MODEL_B_PORT, "B")
        cls.gateway = app_mod.make_server(GATEWAY_PORT)
        cls.threads = [
            threading.Thread(target=cls.model_a.serve_forever, daemon=True),
            threading.Thread(target=cls.model_b.serve_forever, daemon=True),
            threading.Thread(target=cls.gateway.serve_forever, daemon=True),
        ]
        for t in cls.threads:
            t.start()
        _wait_ready()

    @classmethod
    def tearDownClass(cls) -> None:
        for srv in (cls.model_a, cls.model_b, cls.gateway):
            srv.shutdown()
        cls.tmp.cleanup()

    def setUp(self) -> None:
        _api("/api/reset", "POST", {})
        _api("/api/faults", "POST", {"push_failure": False, "readback_mismatch": False})

    def _replay_and_gate(self, scenario: str) -> dict:
        _, scn = _api("/api/scenario", "POST", {"scenario": scenario})
        self.assertEqual(scn["scenario"], scenario)
        code, rep = _api("/api/replay", "POST", {"rounds": 1})
        self.assertEqual(code, 200)
        self.assertEqual(rep["total"], 24)
        code, decision = _api("/api/gate/evaluate", "POST", {})
        self.assertEqual(code, 200)
        return decision

    def test_01_health_and_shadow_records_only(self):
        code, state = _api("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(state["route_state"], "shadow")
        # 线上请求走 A，响应不受影子影响
        code, resp = _api("/api/infer", "POST",
                          {"req_id": "c-000-a", "prompt": "测试"})
        self.assertEqual(resp["served_by"], "A")
        self.assertTrue(resp["shadow"])
        self.assertIsNotNone(resp["text"])
        app_mod.get_state().traffic.wait_drained()
        code, ev = _api("/api/evidence/shadow")
        self.assertEqual(ev["total"], 1)
        self.assertIsNone(ev["rows"][0]["candidate_error"])

    def test_02_bias_scenario_blocked_with_named_evidence(self):
        decision = self._replay_and_gate("bias")
        self.assertEqual(decision["verdict"], "rejected")
        failed = [c for c in decision["checks"] if not c["passed"]]
        fail_ids = {c["check_id"] for c in failed}
        self.assertTrue({"quality_per_group", "quality_group_gap"} & fail_ids)
        # 页面可消费的结构化证据存在且指向 b 组
        per_group = next(c for c in decision["checks"]
                         if c["check_id"] == "quality_per_group")
        self.assertLess(per_group["evidence"]["per_group"]["b"], 0.85)
        # 门禁拒绝时放量必须被拦住，且审计为 failed、状态保持 shadow
        code, roll = _api("/api/rollout/advance", "POST", {})
        self.assertFalse(roll["ok"])
        self.assertEqual(roll["state"], "shadow")
        events = self._rollouts()[0]
        self.assertEqual(events[0]["result"], "failed")
        self.assertIn("门禁", events[0]["reason"])

    def test_03_slow_scenario_blocked_by_latency_evidence(self):
        decision = self._replay_and_gate("slow")
        self.assertEqual(decision["verdict"], "rejected")
        fail_ids = {c["check_id"] for c in decision["checks"] if not c["passed"]}
        self.assertIn("latency_p95_abs", fail_ids)
        # 证据浏览器确实能筛出慢流请求
        code, ev = _api("/api/evidence/shadow")
        slow_b = [r for r in ev["rows"] if r["grp"] == "b" and r["candidate_latency_ms"] > 300]
        self.assertEqual(len(slow_b), 12)

    def test_04_insufficient_sample_blocks(self):
        _api("/api/scenario", "POST", {"scenario": "clean"})
        # 只产生少量线上影子样本（不足 24）
        for req_id in ("c-000-a", "c-001-a", "c-002-b"):
            _api("/api/infer", "POST", {"req_id": req_id, "prompt": "x"})
        self.assertTrue(app_mod.get_state().traffic.wait_drained())
        code, decision = _api("/api/gate/evaluate", "POST", {})
        self.assertEqual(decision["verdict"], "rejected")
        self.assertIn("sample_total",
                      {c["check_id"] for c in decision["checks"] if not c["passed"]})

    def test_05_clean_scenario_approved_and_full_rollout(self):
        decision = self._replay_and_gate("clean")
        self.assertEqual(decision["verdict"], "approved")
        code, r1 = _api("/api/rollout/advance", "POST", {})
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["state"], "canary")
        code, r2 = _api("/api/rollout/advance", "POST", {})
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["state"], "full")
        # full 后线上请求应真正由 B 提供
        code, resp = _api("/api/infer", "POST",
                          {"req_id": "c-000-a", "prompt": "x"})
        self.assertEqual(resp["served_by"], "B")
        self.assertEqual(resp["route_state"], "full")

    def test_06_failed_rollout_never_marked_released(self):
        self._replay_and_gate("clean")
        _api("/api/faults", "POST", {"push_failure": True})
        code, r = _api("/api/rollout/advance", "POST", {})
        self.assertFalse(r["ok"])
        self.assertEqual(r["state"], "shadow")
        code, state = _api("/api/state")
        self.assertEqual(state["route_state"], "shadow")
        events = self._rollouts()[0]
        self.assertEqual(events[0]["result"], "failed")

        # 回读不一致同样必须回退
        _api("/api/faults", "POST", {"push_failure": False, "readback_mismatch": True})
        code, r = _api("/api/rollout/advance", "POST", {})
        self.assertFalse(r["ok"])
        self.assertEqual(r["state"], "shadow")

    def test_07_ui_page_served(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{GATEWAY_PORT}/", timeout=10) as r:
            html = r.read().decode("utf-8")
        self.assertIn("发布门禁", html)
        with urllib.request.urlopen(f"http://127.0.0.1:{GATEWAY_PORT}/app.js",
                                    timeout=10) as r:
            self.assertIn("loadEvidence", r.read().decode("utf-8"))

    def _rollouts(self):
        code, events = _api("/api/rollouts")
        return events, code


def _store_factory(db_path: str):
    from release_gate.storage import Store
    return Store(db_path)


def _wait_ready(timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{GATEWAY_PORT}/api/state", timeout=2) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("services did not become ready")


if __name__ == "__main__":
    unittest.main()
