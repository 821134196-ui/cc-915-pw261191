"""流量执行：线上请求（主路 + 影子）与批量回放。

影子语义：候选模型 B 的调用结果只做记录，绝不影响返回给调用方的响应。
"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .client import call_model
from .config import (
    CANDIDATE_MODEL, MODEL_A_URL, MODEL_B_URL, PRIMARY_MODEL,
)
from .corpus import CORPUS, CorpusItem
from .judge import judge


def _model_url(model: str) -> str:
    return MODEL_B_URL if model == CANDIDATE_MODEL else MODEL_A_URL


class TrafficEngine:
    def __init__(self, store, router) -> None:
        self._store = store
        self._router = router
        self._shadow_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="shadow")
        self._replay_lock = threading.Lock()
        self._inflight = 0
        self._inflight_lock = threading.Lock()
        self._drain = threading.Condition(self._inflight_lock)

    # ---------- 线上请求 ----------
    def _shadow_record(self, run_id: str, item: CorpusItem, prompt: str,
                       primary: dict[str, Any]) -> None:
        with self._inflight_lock:
            self._inflight += 1
        try:
            shadow = call_model(MODEL_B_URL, {"req_id": item.req_id, "prompt": prompt})
            self._store.insert_shadow({
                "run_id": run_id, "req_id": item.req_id, "grp": item.group,
                "prompt": prompt,
                "primary_model": PRIMARY_MODEL, "candidate_model": CANDIDATE_MODEL,
                "primary_text": primary.get("text"),
                "candidate_text": shadow.get("text"),
                "primary_correct": judge(item.req_id, primary.get("text")),
                "candidate_correct": judge(item.req_id, shadow.get("text")),
                "primary_latency_ms": primary.get("latency_ms"),
                "candidate_latency_ms": shadow.get("latency_ms"),
                "primary_error": primary.get("error"),
                "candidate_error": shadow.get("error"),
            })
        finally:
            with self._inflight_lock:
                self._inflight -= 1
                if self._inflight == 0:
                    self._drain.notify_all()

    def handle_live(self, payload: dict[str, Any]) -> dict[str, Any]:
        """处理一次线上请求；B 在任何阶段都额外以影子方式记录。"""
        req_id = str(payload.get("req_id", ""))
        item = next((it for it in CORPUS if it.req_id == req_id), None)
        prompt = str(payload.get("prompt", ""))
        group = item.group if item else payload.get("group", "a")
        state = self._router.state
        target = self._router.pick_target(req_id or prompt or uuid.uuid4().hex)
        primary = call_model(_model_url(target), {"req_id": req_id, "prompt": prompt})

        is_probe = bool(payload.get("probe"))
        if not is_probe:
            run_id = self._store.get_meta("live_run_id", "live")
            self._store.insert_live({
                "req_id": req_id or "adhoc", "grp": group,
                "served_by": target, "route_state": state,
                "correct": judge(req_id, primary.get("text")) if item else None,
                "latency_ms": primary.get("latency_ms"),
                "error": primary.get("error"),
            })
            # 影子只在主路为 A 时才有意义；全量 B 后无需再影子
            if target == PRIMARY_MODEL and state != "full":
                self._shadow_pool.submit(
                    self._shadow_record, run_id,
                    item or CorpusItem(req_id or "adhoc", group, prompt, ""), prompt, primary)

        return {
            "served_by": target, "route_state": state,
            "text": primary.get("text"), "latency_ms": primary.get("latency_ms"),
            "error": primary.get("error"), "shadow": target == PRIMARY_MODEL,
        }

    def wait_drained(self, timeout: float = 30.0) -> bool:
        with self._drain:
            deadline = time.time() + timeout
            while self._inflight > 0 and time.time() < deadline:
                self._drain.wait(timeout=max(0.1, deadline - time.time()))
            return self._inflight == 0

    # ---------- 回放（影子模式，同步等待）----------
    def replay_shadow(self, rounds: int = 1) -> dict[str, Any]:
        if not self._replay_lock.acquire(blocking=False):
            return {"ok": False, "reason": "已有回放任务在执行"}
        run_id = f"replay-{uuid.uuid4().hex[:8]}"
        try:
            items = CORPUS * max(1, rounds)
            self._store.create_replay_run(run_id, "shadow", len(items))
            errors: list[str] = []

            def one(item: CorpusItem) -> None:
                primary = call_model(MODEL_A_URL,
                                     {"req_id": item.req_id, "prompt": item.prompt})
                shadow = call_model(MODEL_B_URL,
                                    {"req_id": item.req_id, "prompt": item.prompt})
                self._store.insert_shadow({
                    "run_id": run_id, "req_id": item.req_id, "grp": item.group,
                    "prompt": item.prompt,
                    "primary_model": PRIMARY_MODEL, "candidate_model": CANDIDATE_MODEL,
                    "primary_text": primary.get("text"),
                    "candidate_text": shadow.get("text"),
                    "primary_correct": judge(item.req_id, primary.get("text")),
                    "candidate_correct": judge(item.req_id, shadow.get("text")),
                    "primary_latency_ms": primary.get("latency_ms"),
                    "candidate_latency_ms": shadow.get("latency_ms"),
                    "primary_error": primary.get("error"),
                    "candidate_error": shadow.get("error"),
                })
                if primary.get("error") or shadow.get("error"):
                    errors.append(item.req_id)

            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(one, items))
            self._store.finish_replay_run(run_id,
                                          "failed" if errors else "done")
            return {"ok": True, "run_id": run_id, "total": len(items),
                    "errors": errors}
        finally:
            self._replay_lock.release()
