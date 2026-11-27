"""路由状态机：shadow → canary → full，变更必须通过探针回读才算成功。

关键不变量：路由变更失败时状态保持/回退为旧值，且审计事件记为 failed，
绝不允许把失败的变更标记成“已放量”。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from .client import call_model
from .config import (
    CANARY_RATIO, CANDIDATE_MODEL, FAULT, MODEL_A_URL, MODEL_B_URL,
    PRIMARY_MODEL, ROUTE_CANARY, ROUTE_FULL, ROUTE_SHADOW, ROUTE_STATES,
)

_NEXT = {
    ROUTE_SHADOW: ROUTE_CANARY,
    ROUTE_CANARY: ROUTE_FULL,
    ROUTE_FULL: None,
}


class Router:
    def __init__(self, store) -> None:
        self._store = store
        self._lock = threading.RLock()
        self._state: str = store.get_meta("route_state", ROUTE_SHADOW)
        if self._state not in ROUTE_STATES:
            self._state = ROUTE_SHADOW

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def _persist(self, state: str) -> None:
        self._state = state
        self._store.set_meta("route_state", state)

    def pick_target(self, key: str) -> str:
        """按当前路由状态与稳定哈希选择实际服务模型。"""
        if self._state == ROUTE_SHADOW:
            return PRIMARY_MODEL
        if self._state == ROUTE_FULL:
            return CANDIDATE_MODEL
        h = sum(key.encode("utf-8")) % 100 / 100.0
        return CANDIDATE_MODEL if h < CANARY_RATIO else PRIMARY_MODEL

    # ---------- 探针回读 ----------
    @staticmethod
    def _probe(target: str) -> dict[str, Any]:
        url = MODEL_B_URL if target == CANDIDATE_MODEL else MODEL_A_URL
        result = call_model(url, {"req_id": "__probe__", "prompt": "route probe",
                                  "probe": True})
        result["target"] = target
        return result

    def _verify(self, expected_state: str) -> dict[str, Any]:
        """按期望状态做多次探针，回读实际分流比例是否与配置一致。"""
        probes: list[dict[str, Any]] = []
        n = 20
        for i in range(n):
            key = f"probe-{i}"
            target = (PRIMARY_MODEL if expected_state == ROUTE_SHADOW
                      else CANDIDATE_MODEL if expected_state == ROUTE_FULL
                      else (CANDIDATE_MODEL if (i % 5) < 1 else PRIMARY_MODEL))
            if FAULT.readback_mismatch:
                # 故障注入：数据面未生效，实际仍把全部探针送到 A
                target = CANDIDATE_MODEL if target == PRIMARY_MODEL else PRIMARY_MODEL
            probes.append(self._probe(target))
        served = [p["raw"].get("model") if p["ok"] and p.get("raw") else "ERR"
                  for p in probes]
        b_ratio = sum(1 for s in served if s == CANDIDATE_MODEL) / n
        err = sum(1 for s in served if s == "ERR") / n
        if err > 0.2:
            return {"ok": False, "reason": "探针错误率过高", "b_ratio": b_ratio,
                    "served": served}
        if expected_state == ROUTE_SHADOW:
            ok = b_ratio == 0.0
        elif expected_state == ROUTE_FULL:
            ok = b_ratio == 1.0
        else:
            ok = abs(b_ratio - CANARY_RATIO) <= 0.15
        return {"ok": ok, "reason": None if ok else "回读分流比例与期望配置不一致",
                "expected_state": expected_state, "b_ratio": round(b_ratio, 3),
                "served": served}

    # ---------- 变更 ----------
    def advance(self) -> dict[str, Any]:
        """推进到下一阶段（shadow→canary→full）。"""
        with self._lock:
            old = self._state
            target = _NEXT[old]
            if target is None:
                return {"ok": False, "reason": f"{old} 已是最终阶段，无可推进状态",
                        "state": old}
            return self._change(old, target)

    def change_to(self, target: str) -> dict[str, Any]:
        with self._lock:
            old = self._state
            if target not in ROUTE_STATES:
                return {"ok": False, "reason": f"未知路由状态 {target}", "state": old}
            if target == old:
                return {"ok": False, "reason": f"当前已是 {target}", "state": old}
            return self._change(old, target)

    def rollback(self) -> dict[str, Any]:
        """回滚：始终允许退回 shadow（即使存在故障注入也只改本地状态）。"""
        with self._lock:
            old = self._state
            if old == ROUTE_SHADOW:
                return {"ok": False, "reason": "当前已在 shadow 状态", "state": old}
            self._persist(ROUTE_SHADOW)
            self._store.record_rollout({
                "from_state": old, "to_state": ROUTE_SHADOW,
                "result": "rolled_back", "reason": "人工回滚",
                "detail": {"fault_push": FAULT.push_failure,
                           "fault_readback": FAULT.readback_mismatch},
            })
            return {"ok": True, "state": ROUTE_SHADOW,
                    "reason": "已回滚至 shadow，变更未生效为放量"}

    def _gate_allows(self, target: str) -> dict[str, Any] | None:
        """放量前提：存在针对当前证据窗口的“已批准”门禁判定。"""
        if target == ROUTE_SHADOW:
            return None
        decision = self._store.latest_decision()
        if decision is None or decision["verdict"] != "approved":
            return {"ok": False, "state": self._state,
                    "reason": "门禁未批准（缺少 approved 判定），禁止分流放量"}
        latest_rows = self._store.shadow_window()
        if latest_rows:
            latest_window = latest_rows[-1]["run_id"]
            if latest_window != decision.get("window_run_id"):
                return {"ok": False, "state": self._state,
                        "reason": "门禁判定已过期：证据窗口在评估后发生变化，请重新评估"}
        return None

    def _change(self, old: str, target: str) -> dict[str, Any]:
        blocked = self._gate_allows(target)
        if blocked is not None:
            self._store.record_rollout({
                "from_state": old, "to_state": target, "result": "failed",
                "reason": blocked["reason"],
                "detail": {"blocked_by": "release_gate", "state_kept": old},
            })
            return blocked
        if FAULT.push_failure:
            # 推送即失败：状态保持旧值，明确记录失败——不能标成已放量
            self._store.record_rollout({
                "from_state": old, "to_state": target, "result": "failed",
                "reason": "路由配置推送失败（故障注入）",
                "detail": {"fault": "push_failure", "state_kept": old},
            })
            return {"ok": False, "state": old,
                    "reason": "路由配置推送失败，状态保持 %s，未放量" % old}

        # 先切状态，再用探针回读校验数据面是否真正生效
        self._persist(target)
        verification = self._verify(target)
        if not verification["ok"]:
            # 回读失败：回退到旧状态并记 failed
            self._persist(old)
            self._store.record_rollout({
                "from_state": old, "to_state": target, "result": "failed",
                "reason": verification.get("reason"),
                "detail": {"verification": verification, "state_kept": old},
            })
            return {"ok": False, "state": old,
                    "reason": f"回读校验失败已回退：{verification.get('reason')}",
                    "verification": verification}

        self._store.record_rollout({
            "from_state": old, "to_state": target, "result": "success",
            "reason": "回读校验通过", "detail": {"verification": verification},
        })
        return {"ok": True, "state": target, "reason": "路由变更成功并通过回读校验",
                "verification": verification}
