"""模型调用客户端：统一处理超时与故障，延迟以服务端测量为准。"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

INFER_TIMEOUT = 5.0


def call_model(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """返回 {ok, status, text, latency_ms, error, raw}。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/infer",
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=INFER_TIMEOUT) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            elapsed = (time.perf_counter() - started) * 1000
            return {
                "ok": True,
                "status": resp.status,
                "text": body.get("text"),
                "latency_ms": body.get("latency_ms") or round(elapsed, 2),
                "error": None,
                "raw": body,
            }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "text": None,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": f"HTTP {exc.code}", "raw": None}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "status": 0, "text": None,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": f"network: {exc}", "raw": None}


def set_scenario_b(base_url: str, scenario: str) -> dict[str, Any]:
    data = json.dumps({"scenario": scenario}).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/scenario", data=data,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=INFER_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))
