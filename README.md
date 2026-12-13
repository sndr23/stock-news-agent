# A股股市资讯监测 Agent

多源聚合的 A 股重大资讯实时推送系统 —— **重大消息立刻推送到微信，日常流水静默丢弃**（财联社式体验）。

## 快速开始

- **系统概览与工程现状**：量化相关深度分析报告已随量化层迁至私有库；本库现状见 [docs/roadmap.md](docs/roadmap.md) 与 [docs/development-plan.md](docs/development-plan.md)
- **实时资讯推送入口**：`python scripts/real_time_push.py`（单次）/ `--loop`（本地常驻）/ `--dry-run`（诊断）
- **量化择时相关入口**（因子采集 / 仓位信号 / 回测 / 中信持仓日报）：已迁至私有库 `sndr23/chinext-timing`
- **云端调度**：cron-job.org 每 30 分钟触发 GitHub Actions（`.github/workflows/realtime-push.yml`）

## 架构

```
多源聚合(11新闻源 + 龙虎榜/业绩预告信号)
  → 源级健康记录(抓取失败 / 成功但无数据分离)
  → 三层近似去重 → 事件级指纹增量检测(48h)
  → 规则预筛(重要度≥0.55 或 高信号词)
  → LLM 严格判定(证据契约/idx对齐/影响分/6档方向/影响范围/事件主体/置信度)
  → 完成态事实守卫(拟/计划/预计等前瞻表述不享受硬事件豁免)
  → 方向解耦(强档直接放行；mildly/neutral 仅高分硬事件按可行动性放行)
  → 噪声拦截(日报栏目/盘面播报/ETF营销/例行进展/观点复盘/重复片段)
  → 同事件合并 + 跨源熔断别名(SIDECAR↔侧车机制) + 同轮题材预算
  → 硬事件升级(同链一次豁免/溢出配额) → PushPlus/企业微信 微信单条快讯(红涨绿跌)
  → pushed_events 记录 score/decision_status/confidence/gate/reason/pref_score/relevance 等决策字段
未判定/未达阈值 → 静默丢弃(记指纹) 或 挂起下轮重试(不记指纹)
状态持久化: GitHub Gist(云端) / logs/real_time_state.json(本地)
源健康持久化: Gist source_health.json(云端) / logs/source_health.json(本地)
```

## 模块

| 模块 | 职责 | 状态 |
|---|---|---|
| `scripts/real_time_push.py` | **生产主流程**（抓取→去重→指纹→预筛→LLM判定→合并→推送→状态） | ✅ 唯一入口 |
| `src/tools/data_fetchers.py` | 11 新闻源 + 2 信号源并行抓取、源级成败状态、三层去重、沪深300成分股缓存 | ✅ |
| `src/tools/calculators.py` | 预筛评分/规则方向/板块推断/事件签名去重/展示限流 | ✅ 生产用部分函数 |
| `src/tools/keyword_tables.py` | 共享关键词表（单一事实来源）+ 英文缩写词边界匹配 | ✅ |
| `src/tools/push.py` | PushPlus/企业微信/WxPusher 三后端 + 重试 | ✅ |
| `src/llm_client.py` | LLM 调用与 JSON 容错解析（共享客户端） | ✅ 2026-08-06 抽取 |
| `src/agent/` | LangGraph 批处理管线（历史汇总报告引擎） | ⚠️ DEPRECATED，无生产入口 |
| `daily-review/` | 每日技术面复盘报告（本地生成 HTML） | ⚠️ 独立辅助功能，不入库 |

> **量化择时系统已迁移（2026-10-15 切换完成）**：创业板择时（E1 无掩码生产版）现维护于私有库 `sndr23/chinext-timing`，本库仅保留资讯管线依赖的共享工具（`src/strategy/{data,data_freshness,state_io}.py`）。

## 定时推送全景（当前生效）

| 时间 | 推送 | workflow |
|---|---|---|
| 08:45 | 盘前简报 | market-brief |
| 盘中×N | 实时资讯（每30分钟） | realtime-push |
| 15:10 | 盘后复盘 | market-brief |

> 已停用：~~strategy-daily（18:00 选股策略日报）~~
>
> **已迁出（2026-10-15 切换完成）**：创业板仓位信号（14:45）、因子采集、中信持仓日报、
> 信号质量回测、择时质量周报等择时链路 workflow 已随量化层迁至私有库 `sndr23/chinext-timing`，本库不再承载。

## 关键设计

- **LLM 严格判定**：预筛通过的全部候选必须由 LLM 判定推/不推（2026-08-03 起无规则直推）；按 idx 精确对齐防漏推；批次失败挂起下轮重试
- **LLM 证据契约（2026-12-13）**：模型只依据输入中的标题/正文/发布时间/来源及近48h同主体上下文判断；新增 `decision_status`（push/reject/uncertain）与 `confidence`（high/medium/low），`uncertain` 强制不推，避免正文截断或证据不足时把计划、传闻当事实
- **总超时熔断**：单轮 LLM 判定 300s 上限，防多批重试叠加突破 Actions 10min（2026-08-06）
- **双层去重**：事件级指纹（跨轮）+ 推送级事件签名（跨源同事件，LCS/Jaccard/方向守卫）
- **源健康监测（2026-12-13）**：`_parallel_fetch` 保存每源 `ok/failed`；健康状态新增 `failed_streak`，失败与成功但为空分别告警，全源失败不再误判为市场静默；状态走独立 Gist 文件跨轮持久化
- **候选溢出挂起**：超上限候选进 pending 下轮重试（最多 3 轮），不再永久漏推（2026-08-06）
- **状态并发安全**：Gist 读-改-写合并，本地与云端并发不互相覆盖
- **词边界匹配**：ST/IPO 等英文缩写词边界感知，防 STorage/nAMD 误命中（2026-08-06）
- **红涨绿跌**：A 股惯例配色 + emoji 表达方向
- **方向解耦（2026-11-07）**：`direction` 回归语义标签；`bullish/bearish` 直接放行，`mildly_bullish/mildly_bearish/neutral` 仅高分（≥6）硬事件按 `_candidate_actionability`（宏观数据/重大合同/硬数字+官方动作 + 可信来源）放行，低分软观点继续拦截
- **完成态过滤（2026-12-13）**：新增 `_is_completed_major_deal_event`；预筛仍允许“拟签约/计划扩产/有望中标”等前瞻动作送 LLM，但静默期、风险降级与噪声豁免只认已完成事实，避免计划被当作确定性事件
- **硬事件升级（2026-11-07）**：`same_event / topic_saturated` 从纯否决改为「硬事实同链一次 override」；`_HARD_EVENT_NOVELTY_GROUPS` 增加 `capex_or_build`（拟建/建厂/算力投资），同链已消费后继续拦截
- **噪声扩展（2026-11-07）**：`_extra_noise_reason` 覆盖 ETF 营销、例行进展公告、观点复盘、来源拼接重复片段；带硬事实（获批/营收/同比/供需/量产）的标题豁免，watchlist 硬公告直通语义保留，例行进展由 `_watch_direct_routine_reason` 单独收口
- **同轮预算与溢出配额（2026-11-07）**：`RT_ROUND_TOPIC_LIMIT`（默认 2）限制同轮同题材推送簇，`RT_HARD_EVENT_QUOTA`（默认 2）为溢出层保留硬事件槽位，避免同时间戳批量刷屏
- **决策留痕（2026-12-13）**：`pushed_events` 与 `candidate_events` 写入 `score / decision_status / confidence / gate / reason / pref_score / relevance` 等字段；推送记录继续保留 `noise_reason / watch_direct / topic_exemption_chain / hard_event_override`，支持精确回放与质量复盘

## 工程审查台账（2026-08-22 第三轮核查结论）

| 项 | 结论 | 现状 |
|---|---|---|
| Gist 读-改-写非原子 | ✅ 已达平台最佳实践 | GitHub Gist PATCH 不支持 `If-Match/ETag` 写锁（2026-08-22 实证）；以**写前合并 + fail-stop + workflow concurrency** 三重防护，冲突窗口压缩到单次写入，是平台内最优解 |
| `config.py` import 副作用清代理 | ✅ 已守卫 | 模块级副作用被 `_config_initialized` 守卫包住只执行一次（测试 reload 不重入）；且仅对非 `openrouter.ai` 中转风格清除代理，兼顾官方需科学与国内中转免代理，属有意设计 |
| `run_once` 5b 挂起条目写 `seen[pushed=False]` | ✅ 已修复 | 落选者写 seen 前有 `if not _j.get("judged", True): continue` —— 未判定挂起条目跳过不落指纹，让下轮重入判定，符合"未判定不落指纹"策略 |

以上核查为**只读审查**，无代码改动——三处均已防御到位（详见深度分析报告附注）。

## 测试

```bash
PUSHPLUS_TOKEN=dummy python -m pytest tests/ -q -m "unit" -p no:cacheprovider   # 当前工作区 668 passed, 1 deselected
```

测试需提供 `PUSHPLUS_TOKEN=dummy`（或 `WECOM_WEBHOOK`）：`scripts/real_time_push.py` 在无推送后端时抛错，部分用例依赖该环境变量。

CI 已接入全量 unit 测试门禁（`python -m pytest tests/ -q -m unit`，step env 提供 `PUSHPLUS_TOKEN=dummy`），防止重构/依赖升级回归。

## 依赖

生产运行时**零 `langgraph`/`langchain` 依赖**（2026-08-21 移除——LLM 调用为纯 `httpx`，仅历史批处理包 `src/agent/` 曾引用 langgraph，现已无生产入口）。版本约束见 `requirements.txt` / `requirements-cloud.txt`。

## 环境变量

见 `.ENV` 模板与部署文档：`OPENROUTER_API_KEY`（LLM 判定）、`PUSHPLUS_TOKEN`/`WECOM_WEBHOOK`（推送）、`GIST_TOKEN`/`GIST_ID`（云端状态，必须同时配置；只配置一个会拒绝运行；同时保存主状态与 `source_health.json` 源健康状态）、`RT_PUSH_MODE`（strict/standard/loose）、`RT_ALWAYS_ON`、`RT_MAX_CANDIDATES`、`RT_POLL_SECONDS`、`RT_HARD_EVENT_QUOTA`（溢出层硬事件保留槽位，默认 2）、`RT_ROUND_TOPIC_LIMIT`（同轮同题材推送上限，默认 2）。后两项在云端可配置为 Actions Secret，未配置时走代码默认值。

## 分析报告

- **资讯覆盖扩展与硬信号研究**：[docs/资讯覆盖扩展与硬信号事件研究_20260822.html](docs/资讯覆盖扩展与硬信号事件研究_20260822.html)（2026-08-22）
- **数据源加固方案**：[docs/数据源加固方案_20260822.md](docs/数据源加固方案_20260822.md)（2026-08-22）
- **推送质量修复（2026-11-07）**：方向解耦 / 硬事件 override / 噪声扩展 / 跨源熔断别名 / 同轮题材预算 / 溢出排序配额 / 决策留痕；13 个新增回归用例见 `tests/test_push_quality_fixes_20261106.py`

> 量化相关分析报告（项目深度分析/全链路审计/择时系统说明等）已随量化层迁移出本库，见私有库 `sndr23/chinext-timing`。
