"""发布门禁引擎：只有样本量达标且质量、延迟两类指标全部在阈值内才批准。

每项检查产出结构化证据，页面可据此回答“哪项证据阻止了发布”。
"""
from __future__ import annotations

from typing import Any

from .config import THRESHOLDS, GateThresholds
from .corpus import GROUPS
from .metrics import summarize

T = THRESHOLDS


def _check(check_id: str, name: str, passed: bool, evidence: dict[str, Any],
           blocking: bool = True) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "name": name,
        "passed": bool(passed),
        "blocking": blocking,
        "evidence": evidence,
    }


def evaluate(rows: list[dict[str, Any]], *,
             live_count: int = 0,
             coverage: float | None = None,
             run_id: str | None = None,
             thresholds: GateThresholds = T) -> dict[str, Any]:
    """对一个影子证据窗口执行全部门禁检查。"""
    stats = summarize(rows)
    total = stats["total"]
    overall = stats["overall"]
    groups = stats["groups"]
    checks: list[dict[str, Any]] = []

    # ---- 1. 样本量（硬性前提，不达标时其余指标不具统计意义）----
    checks.append(_check(
        "sample_total", "总样本量达标",
        total >= thresholds.min_total_samples,
        {"actual": total, "threshold": thresholds.min_total_samples},
    ))
    per_group_ok = all(
        groups.get(g, {}).get("n", 0) >= thresholds.min_sample_per_group for g in GROUPS
    )
    checks.append(_check(
        "sample_per_group", "各分组样本量达标",
        per_group_ok,
        {"actual": {g: groups.get(g, {}).get("n", 0) for g in GROUPS},
         "threshold": thresholds.min_sample_per_group},
    ))

    # ---- 2. 影子覆盖率：影子只记录结果，覆盖率不足说明证据不完整 ----
    if coverage is None:
        coverage = (total / live_count) if live_count else (1.0 if total else 0.0)
    checks.append(_check(
        "shadow_coverage", "影子流量覆盖率达标",
        coverage >= thresholds.min_coverage,
        {"coverage": round(coverage, 4), "threshold": thresholds.min_coverage,
         "shadow_requests": total, "reference_requests": live_count or total},
    ))

    # 样本量不足时，比率类指标直接判负并标注，避免 0 除或误导
    if total < thresholds.min_total_samples:
        for cid, cname in (
            ("quality_overall", "候选整体正确率达标"),
            ("quality_per_group", "候选各分组正确率达标（分组偏差）"),
            ("quality_group_gap", "分组间正确率差值达标"),
            ("latency_p95_abs", "候选 p95 延迟绝对值达标"),
            ("latency_p95_ratio", "候选/基线 p95 延迟比值达标"),
            ("error_rate", "候选错误率达标"),
        ):
            checks.append(_check(cid, cname, False,
                                 {"skipped": "样本量不足，无法评估"}))
        return _build_result(checks, stats, run_id)

    # ---- 3. 质量指标（拦截分组偏差）----
    checks.append(_check(
        "quality_overall", "候选整体正确率达标",
        overall["candidate_correctness"] >= thresholds.min_correctness,
        {"candidate_correctness": round(overall["candidate_correctness"], 4),
         "primary_correctness_ref": round(
             sum(1 for r in rows if r.get("primary_correct") == 1) / total, 4),
         "threshold": thresholds.min_correctness},
    ))

    per_group_correct = {g: groups[g]["candidate_correctness"] for g in GROUPS if g in groups}
    checks.append(_check(
        "quality_per_group", "候选各分组正确率达标（分组偏差）",
        all(v >= thresholds.min_group_correctness for v in per_group_correct.values()),
        {"per_group": {g: round(v, 4) for g, v in per_group_correct.items()},
         "threshold": thresholds.min_group_correctness},
    ))

    gap = (max(per_group_correct.values()) - min(per_group_correct.values())
           if per_group_correct else 0.0)
    checks.append(_check(
        "quality_group_gap", "分组间正确率差值达标",
        gap <= thresholds.max_group_gap,
        {"gap": round(gap, 4), "threshold": thresholds.max_group_gap,
         "per_group": {g: round(v, 4) for g, v in per_group_correct.items()}},
    ))

    # ---- 4. 延迟指标（拦截慢流）----
    checks.append(_check(
        "latency_p95_abs", "候选 p95 延迟绝对值达标",
        overall["candidate_p95_ms"] <= thresholds.max_p95_ms,
        {"candidate_p95_ms": round(overall["candidate_p95_ms"], 2),
         "threshold_ms": thresholds.max_p95_ms},
    ))
    base_p95 = overall["primary_p95_ms"]
    ratio = overall["candidate_p95_ms"] / base_p95 if base_p95 > 0 else float("inf")
    checks.append(_check(
        "latency_p95_ratio", "候选/基线 p95 延迟比值达标",
        ratio <= thresholds.max_p95_ratio,
        {"ratio": round(ratio, 3) if ratio != float("inf") else None,
         "candidate_p95_ms": round(overall["candidate_p95_ms"], 2),
         "primary_p95_ms": round(base_p95, 2),
         "threshold": thresholds.max_p95_ratio},
    ))

    # ---- 5. 错误率 ----
    checks.append(_check(
        "error_rate", "候选错误率达标",
        overall["candidate_error_rate"] <= thresholds.max_error_rate,
        {"candidate_error_rate": round(overall["candidate_error_rate"], 4),
         "threshold": thresholds.max_error_rate},
    ))

    return _build_result(checks, stats, run_id)


def _build_result(checks: list[dict[str, Any]], stats: dict[str, Any],
                  run_id: str | None) -> dict[str, Any]:
    blocking = [c for c in checks if not c["passed"] and c["blocking"]]
    verdict = "approved" if not blocking else "rejected"
    summary = (
        "全部检查通过，允许进入下一阶段分流"
        if verdict == "approved"
        else f"{len(blocking)} 项检查未通过：" + "、".join(c["name"] for c in blocking)
    )
    return {
        "verdict": verdict,
        "run_id": run_id,
        "window_run_id": run_id,
        "total_samples": stats["total"],
        "stats": stats,
        "checks": checks,
        "summary": summary,
    }
