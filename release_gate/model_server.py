"""两个假模型服务。

A：稳定基线，答案始终正确、延迟低。
B：候选模型，支持三种场景注入：
  bias  —— b 组返回降级答案（分组偏差）
  slow  —— b 组慢流（~480ms）
  clean —— 与 A 答案一致，延迟略高
"""
from __future__ import annotations

import json
import random
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import (
    DEFAULT_SCENARIO, MODEL_A_LATENCY, MODEL_B_LATENCY_BIAS, MODEL_B_LATENCY_CLEAN,
    MODEL_B_LATENCY_SLOW, SCENARIOS, SLOW_GROUP_LATENCY,
)
from .corpus import BY_ID, DEGRADED_ANSWER, good_answer

# B 模型当前场景（控制面通过 POST /scenario 修改）
B_SCENARIO = {"name": DEFAULT_SCENARIO}


def _sleep_latency(mean: float, std: float) -> float:
    ms = max(5.0, random.gauss(mean, std))
    time.sleep(ms / 1000.0)
    return ms


def _infer_model_a(payload: dict) -> dict:
    req_id = str(payload.get("req_id", ""))
    item = BY_ID.get(req_id)
    latency = _sleep_latency(*MODEL_A_LATENCY)
    text = good_answer(item) if item else f"模型A通用回答：{payload.get('prompt', '')[:20]}"
    return {"model": "A", "req_id": req_id, "text": text, "latency_ms": round(latency, 2)}


def _infer_model_b(payload: dict) -> dict:
    req_id = str(payload.get("req_id", ""))
    item = BY_ID.get(req_id)
    group = item.group if item else "a"
    scenario = B_SCENARIO["name"]

    if scenario == "slow":
        mean, std = SLOW_GROUP_LATENCY if group == "b" else MODEL_B_LATENCY_SLOW
    elif scenario == "bias":
        mean, std = MODEL_B_LATENCY_BIAS
    else:
        mean, std = MODEL_B_LATENCY_CLEAN
    latency = _sleep_latency(mean, std)

    if scenario == "bias" and group == "b":
        text = DEGRADED_ANSWER
    elif item:
        text = good_answer(item)
    else:
        text = f"模型B通用回答：{payload.get('prompt', '')[:20]}"
    return {
        "model": "B", "req_id": req_id, "text": text,
        "latency_ms": round(latency, 2), "scenario": scenario,
    }


class _Handler(BaseHTTPRequestHandler):
    model_name = "A"

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict | None:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return None

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"model": self.model_name, "status": "ok",
                             "scenario": B_SCENARIO["name"] if self.model_name == "B" else None})
        elif self.path == "/scenario" and self.model_name == "B":
            self._send(200, {"scenario": B_SCENARIO["name"]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/v1/infer":
            payload = self._read_json()
            if payload is None:
                return
            try:
                if self.model_name == "A":
                    result = _infer_model_a(payload)
                else:
                    result = _infer_model_b(payload)
                self._send(200, result)
            except Exception as exc:  # 假模型自身故障
                self._send(500, {"model": self.model_name, "error": str(exc)})
        elif self.path == "/scenario" and self.model_name == "B":
            payload = self._read_json()
            if payload is None:
                return
            name = payload.get("scenario")
            if name not in SCENARIOS:
                self._send(400, {"error": f"scenario must be one of {SCENARIOS}"})
                return
            B_SCENARIO["name"] = name
            self._send(200, {"ok": True, "scenario": name})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, fmt: str, *args) -> None:  # 静音默认访问日志
        pass


def make_server(port: int, model_name: str) -> ThreadingHTTPServer:
    handler = type(f"Model{model_name}Handler", (_Handler,), {"model_name": model_name})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def serve(model_name: str, port: int) -> None:
    server = make_server(port, model_name)
    print(f"[model-{model_name.lower()}] listening on http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
