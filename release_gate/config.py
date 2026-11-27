"""全局配置：端口、门禁阈值与假模型行为参数。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "gate.db")
WEB_DIR = os.path.join(BASE_DIR, "web")

# 端口
GATEWAY_PORT = 8400
MODEL_A_PORT = 8401
MODEL_B_PORT = 8402

MODEL_A_URL = f"http://127.0.0.1:{MODEL_A_PORT}"
MODEL_B_URL = f"http://127.0.0.1:{MODEL_B_PORT}"
MODEL_MODELS = ("A", "B")
PRIMARY_MODEL = "A"
CANDIDATE_MODEL = "B"

# 路由状态
ROUTE_SHADOW = "shadow"      # 全量走 A，B 仅影子
ROUTE_CANARY = "canary"      # 80% A / 20% B，B 的剩余流量继续影子
ROUTE_FULL = "full"          # 全量走 B
ROUTE_STATES = (ROUTE_SHADOW, ROUTE_CANARY, ROUTE_FULL)
CANARY_RATIO = 0.2

# B 模型的可注入场景
SCENARIO_BIAS = "bias"       # 分组偏差：b 组答案降级
SCENARIO_SLOW = "slow"       # 慢流：b 组高延迟
SCENARIO_CLEAN = "clean"     # 与 A 质量相当，延迟略高
SCENARIOS = (SCENARIO_BIAS, SCENARIO_SLOW, SCENARIO_CLEAN)
DEFAULT_SCENARIO = SCENARIO_BIAS


@dataclass(frozen=True)
class GateThresholds:
    min_sample_per_group: int = 10          # 每个分组最少影子样本
    min_total_samples: int = 24             # 总样本下限
    min_coverage: float = 0.95              # 影子覆盖率（影子/主路请求）
    min_correctness: float = 0.90           # 候选整体正确率
    min_group_correctness: float = 0.85     # 候选单组正确率（拦截分组偏差）
    max_group_gap: float = 0.10             # 两组正确率最大差值
    max_p95_ms: float = 300.0               # 候选 p95 延迟绝对上限
    max_p95_ratio: float = 3.0              # 候选/基线 p95 比值上限（小样本留统计余量）
    max_error_rate: float = 0.02            # 候选错误率上限


THRESHOLDS = GateThresholds()

# 假模型延迟与故障参数（毫秒）
MODEL_A_LATENCY = (35.0, 4.0)               # 正态分布 (均值, 标准差)
MODEL_B_LATENCY_CLEAN = (75.0, 8.0)
MODEL_B_LATENCY_BIAS = (75.0, 8.0)
MODEL_B_LATENCY_SLOW = (75.0, 8.0)
SLOW_GROUP_LATENCY = (480.0, 30.0)          # slow 场景下 b 组额外延迟
MODEL_ERROR_RATE = 0.0                      # 假模型默认不产生 5xx


@dataclass
class FaultFlags:
    """网关路由变更的故障注入开关（运行时可通过 API 修改）。"""
    push_failure: bool = False     # 配置推送直接失败
    readback_mismatch: bool = False  # 推送成功但探针回读与期望不一致


FAULT = FaultFlags()


def ensure_dirs() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
