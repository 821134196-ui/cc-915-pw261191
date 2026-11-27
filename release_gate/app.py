"""控制面 HTTP 服务：数据面代理、回放、门禁评估、路由变更、页面托管。"""
from __future__ import annotations

import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .config import (
    GATEWAY_PORT, MODEL_B_URL, ROUTE_STATES, SCENARIOS, THRESHOLDS, WEB_DIR, FAULT,
)
from .client import set_scenario_b
from .gate import evaluate
from .router import Router
from .storage import Store
from .traffic import TrafficEngine


class AppState:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.router = Router(store)
        self.traffic = TrafficEngine(store, self.router)


STATE: AppState | None = None


def get_state() -> AppState:
    global STATE
    if STATE is None:
        STATE = AppState(Store())
    return STATE


class AppHandler(BaseHTTPRequestHandler):
    server_version = "ReleaseGate/1.0"

    # ---------- 基础工具 ----------
    def _send_json(self, code: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict | None:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid json"})
            return None

    # ---------- 路由 ----------
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            self._handle_api_get(path)
        else:
            self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if not path.startswith("/api/"):
            self._send_json(404, {"error": "not found"})
            return
        self._handle_api_post(path)

    # ---------- API GET ----------
    def _handle_api_get(self, path: str) -> None:
        st = get_state()
        if path == "/api/state":
            self._send_json(200, {
                "route_state": st.router.state,
                "route_states": ROUTE_STATES,
                "scenario": st.store.get_meta("scenario_b", "bias"),
                "scenarios": SCENARIOS,
                "faults": {"push_failure": FAULT.push_failure,
                           "readback_mismatch": FAULT.readback_mismatch},
                "thresholds": THRESHOLDS.__dict__,
            })
        elif path == "/api/decisions/latest":
            self._send_json(200, st.store.latest_decision())
        elif path == "/api/rollouts":
            self._send_json(200, st.store.list_rollouts())
        elif path == "/api/replay/runs":
            self._send_json(200, st.store.list_replay_runs())
        elif path == "/api/evidence/shadow":
            run_id = self.path.split("run_id=")[1] if "run_id=" in self.path else None
            rows = st.store.shadow_window(run_id)
            self._send_json(200, {"rows": rows, "total": len(rows)})
        elif path == "/api/evidence/live":
            self._send_json(200, {"rows": st.store.list_live()})
        else:
            self._send_json(404, {"error": "not found"})

    # ---------- API POST ----------
    def _handle_api_post(self, path: str) -> None:
        st = get_state()
        payload = self._body()
        if payload is None:
            return

        if path == "/api/infer":
            self._send_json(200, st.traffic.handle_live(payload))

        elif path == "/api/replay":
            rounds = int(payload.get("rounds", 1))
            result = st.traffic.replay_shadow(rounds=rounds)
            self._send_json(200 if result.get("ok") else 409, result)

        elif path == "/api/gate/evaluate":
            run_id = payload.get("run_id")
            rows = st.store.shadow_window(run_id)
            if not rows:
                self._send_json(409, {"error": "没有影子证据，请先执行回放或产生线上流量"})
                return
            live_count = st.store.count_live()
            decision = evaluate(rows, live_count=live_count,
                                run_id=run_id or rows[-1]["run_id"])
            decision["id"] = st.store.save_decision(decision)
            self._send_json(200, decision)

        elif path == "/api/scenario":
            name = payload.get("scenario")
            if name not in SCENARIOS:
                self._send_json(400, {"error": f"scenario must be one of {SCENARIOS}"})
                return
            try:
                set_scenario_b(MODEL_B_URL, name)
            except Exception as exc:  # 模型服务不可达
                self._send_json(502, {"error": f"模型B不可达: {exc}"})
                return
            st.store.set_meta("scenario_b", name)
            self._send_json(200, {"ok": True, "scenario": name})

        elif path == "/api/faults":
            FAULT.push_failure = bool(payload.get("push_failure", FAULT.push_failure))
            FAULT.readback_mismatch = bool(
                payload.get("readback_mismatch", FAULT.readback_mismatch))
            self._send_json(200, {"ok": True,
                                  "push_failure": FAULT.push_failure,
                                  "readback_mismatch": FAULT.readback_mismatch})

        elif path == "/api/rollout/advance":
            self._send_json(200, st.router.advance())
        elif path == "/api/rollout/change":
            self._send_json(200, st.router.change_to(payload.get("state", "")))
        elif path == "/api/rollout/rollback":
            self._send_json(200, st.router.rollback())

        elif path == "/api/reset":
            st.store.reset()
            st.router._persist("shadow")  # noqa: SLF001
            FAULT.push_failure = False
            FAULT.readback_mismatch = False
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"error": "not found"})

    # ---------- 静态页面 ----------
    def _serve_static(self, path: str) -> None:
        if path in ("/", ""):
            path = "/index.html"
        safe = os.path.normpath(path).lstrip("/")
        full = os.path.join(WEB_DIR, safe)
        if not full.startswith(WEB_DIR) or not os.path.isfile(full):
            self._send_json(404, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        pass


def make_server(port: int = GATEWAY_PORT) -> ThreadingHTTPServer:
    get_state()  # 预初始化
    server = ThreadingHTTPServer(("127.0.0.1", port), AppHandler)
    server.daemon_threads = True
    return server


def serve(port: int = GATEWAY_PORT) -> None:
    server = make_server(port)
    print(f"[gateway] control plane + UI on http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
