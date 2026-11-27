"""统计工具：正确率、分组拆解、p95 延迟、错误率。"""
from __future__ import annotations

import math
from typing import Any

from .corpus import GROUPS


def percentile(values: list[float], p: float) -> float:
    """最近秩百分位（nearest-rank），空序列返回 0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return float(ordered[rank - 1])


def _rate(part: int, whole: int) -> float:
    return part / whole if whole else 0.0


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把影子证据行汇总为门禁所需的全部指标。"""
    total = len(rows)
    by_group: dict[str, list[dict[str, Any]]] = {g: [] for g in GROUPS}
    for r in rows:
        by_group.setdefault(r["grp"], []).append(r)

    groups: dict[str, Any] = {}
    for g, grows in by_group.items():
        n = len(grows)
        cand_correct = sum(1 for r in grows if r.get("candidate_correct") == 1)
        prim_correct = sum(1 for r in grows if r.get("primary_correct") == 1)
        cand_errors = sum(1 for r in grows if r.get("candidate_error"))
        prim_errors = sum(1 for r in grows if r.get("primary_error"))
        cand_lat = [r["candidate_latency_ms"] for r in grows
                    if r.get("candidate_latency_ms") is not None and not r.get("candidate_error")]
        prim_lat = [r["primary_latency_ms"] for r in grows
                    if r.get("primary_latency_ms") is not None and not r.get("primary_error")]
        groups[g] = {
            "n": n,
            "candidate_correctness": _rate(cand_correct, n),
            "primary_correctness": _rate(prim_correct, n),
            "candidate_p95_ms": percentile(cand_lat, 95),
            "primary_p95_ms": percentile(prim_lat, 95),
            "candidate_error_rate": _rate(cand_errors, n),
            "primary_error_rate": _rate(prim_errors, n),
        }

    cand_correct = sum(1 for r in rows if r.get("candidate_correct") == 1)
    cand_errors = sum(1 for r in rows if r.get("candidate_error"))
    cand_lat = [r["candidate_latency_ms"] for r in rows
                if r.get("candidate_latency_ms") is not None and not r.get("candidate_error")]
    prim_lat = [r["primary_latency_ms"] for r in rows
                if r.get("primary_latency_ms") is not None and not r.get("primary_error")]

    overall = {
        "n": total,
        "candidate_correctness": _rate(cand_correct, total),
        "candidate_p95_ms": percentile(cand_lat, 95),
        "primary_p95_ms": percentile(prim_lat, 95),
        "candidate_error_rate": _rate(cand_errors, total),
    }
    return {"total": total, "groups": groups, "overall": overall}
