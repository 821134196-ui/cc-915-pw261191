# 本地模型服务发布门禁

零第三方依赖的模型发布门禁演示系统（Python 标准库 + 原生前端），实现：

- **两个假模型**：A 为稳定基线（快且准），B 为候选模型，可注入三种场景
  - `bias`：分组偏差，b 组返回降级答案
  - `slow`：慢流，b 组延迟 ~480ms
  - `clean`：质量与 A 相当，延迟略高
- **影子流量只记录结果**：候选 B 的调用异步落库，绝不影响返回给调用方的响应
- **发布门禁**：样本量达标 **且** 质量、延迟两类指标全部在阈值内才批准，共 9 项结构化检查
- **路由状态机** `shadow → canary(20%) → full`：变更后探针回读校验，失败立即回退并审计为 `failed`，**路由变更失败不会被标成已放量**
- **回放页面**：带分组偏差/慢流标记的证据浏览器，可逐项查看“哪条证据阻止了发布”

## 快速开始

```bash
python3 run_all.py
# 打开 http://127.0.0.1:8400/
```

端口：网关/控制面 8400，模型 A 8401，模型 B 8402。数据落在 `data/gate.db`（SQLite）。

### 页面操作流

1. 选择 B 的场景（bias / slow / clean）
2. 执行影子回放（24 条语料，a/b 组各 12）
3. 执行门禁评估，查看每项检查的通过/拦截证据
4. 门禁批准后才能推进路由；可勾选故障注入（推送失败 / 回读不一致）验证失败语义
5. 在证据浏览器按分组、偏差、慢流筛选，点击单条请求查看双模型输出对比

## 门禁检查项（`release_gate/gate.py`）

| 检查 | 阈值 | 拦截目标 |
| --- | --- | --- |
| 总样本量 | ≥ 24 | 样本不足 |
| 各分组样本量 | 每组 ≥ 10 | 分组证据缺失 |
| 影子覆盖率 | ≥ 0.95 | 证据不完整 |
| 整体正确率 | ≥ 0.90 | 质量下降 |
| 各分组正确率 | 每组 ≥ 0.85 | **分组偏差** |
| 组间正确率差值 | ≤ 0.10 | **分组偏差** |
| 候选 p95 延迟 | ≤ 300ms | **慢流** |
| 候选/基线 p95 比值 | ≤ 3.0 | 相对延迟劣化 |
| 候选错误率 | ≤ 0.02 | 模型故障 |

样本量不达标时，比率类检查直接判负并标注“样本量不足”，不做误导性统计。

## 路由变更的失败语义（`release_gate/router.py`）

每次 `advance/change` 依次经过三道关，任一失败都保持/回退旧状态并写 `failed` 审计：

1. **门禁前提**：必须存在针对当前证据窗口的 `approved` 判定（证据更新后判定自动过期）
2. **配置推送**：`push_failure` 故障注入时状态保持旧值
3. **探针回读**：20 次探针核对实际分流比例，不一致即回退（`readback_mismatch` 注入）

## CLI

```bash
python3 -m release_gate.cli scenario bias   # 切场景
python3 -m release_gate.cli replay          # 影子回放
python3 -m release_gate.cli gate            # 门禁评估
python3 -m release_gate.cli rollout advance # 推进路由
python3 -m release_gate.cli rollout rollback
python3 -m release_gate.cli reset
```

## 测试

```bash
python3 -I tests/test_gate.py    # 门禁引擎 6 项（偏差/慢流/样本不足/覆盖率/错误率）
python3 -I tests/test_router.py  # 路由状态机 8 项（失败不标放量、回退、过期判定）
python3 -I tests/test_e2e.py     # 真实 HTTP 端到端 7 项
```

## 目录结构

```
release_gate/
  config.py       端口、阈值、假模型延迟参数、故障开关
  corpus.py       回放语料（24 条，a/b 两组）与期望关键词
  model_server.py 两个假模型 HTTP 服务
  client.py       模型调用客户端（超时/故障统一处理）
  traffic.py      线上请求（主路+异步影子）与批量回放
  router.py       路由状态机 + 探针回读 + 失败回退
  gate.py         门禁引擎（9 项检查与结构化证据）
  metrics.py      正确率/分组拆解/p95 统计
  judge.py        本地质量裁判（期望关键词匹配）
  storage.py      SQLite 持久层（证据/判定/审计）
  app.py          控制面 HTTP API + 静态页面托管
web/              回放页面（原生 HTML/CSS/JS，无构建）
tests/            单元与端到端测试
```
