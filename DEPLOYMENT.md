# 部署与成本评估报告（中小厂交付模板）

这份文档对应关卡 16~19，是中小厂 JD 里「完成本地化部署与基础推理测试，输出部署与性能评估报告」
以及「现场演示、需求对接、驻场开发」的直接产物。**填完的数字必须来自实测**，
单价请按模型厂商当前官方报价填写——本模板不内置任何价格，避免把过时报价当事实写进简历。

面试官看这份文档，主要想确认三件事：你能不能在受限环境里把东西跑起来、
你算不算得清账、你有没有把验收边界写清楚。

---

## 0. 一页结论（先写这段，其余都是支撑材料）

> **两种约束、两套结论，数字都来自 2026-12-03 实测（关卡 16）：**
>
> **A · 云 API POC（数据可出内网、无自有 GPU）**：agicto 中转 deepseek-flash，
> 单次 **$0.00685**（loop；graph $0.006089），p95 **8.31 秒**（loop；graph 6.46 秒），
> 34 条严格任务成功率 **14.7% / 11.8%**、工具选择准确率 **82.4% / 85.3%**、
> 答案命中 **33/34**。最低硬件 = 能跑 Python 3.12 的机器，边际成本随调用量线性增长。
>
> **B · 本地量化（数据不出内网，已有 1 张 8GB GPU）**：Qwen3-8B-Q4_K_M + llama.cpp，
> p95 **4.13 秒**、p50 **1.66 秒**（数字上比云 loop 快 50.3%，但非同模型、且输出 token 仅云侧 1/5，不作快慢优劣结论），
> 34 条严格任务成功率 **38.2%**、工具选择准确率 **85.3%**、注入拦截 **100%**；
> 显存峰值 **5.85 GiB**、推理均功耗 **106 W** / 峰值 **129.8 W**；
> 边际成本只有电费（$0.10/kWh 为假设，满负载 ≈ **$7.63/月**），
> 仅电费口径盈亏平衡 **1114 次/月**，加折旧与人力后按实际采购价重算。
> **100 并发单卡撑不住**：本机吞吐拐点在并发 2~4（≈0.61 req/s），
> 100 并发需约 30+ 张同规格卡或换 vLLM 连续批处理，见第 5 / 12 节。
>
> **关键口径｜这是部署形态对照，不是模型能力对照**：云侧是 agicto 托管 API 模型
> （`.env` 现为 `deepseek-v4-flash`，34 条评测时 `model` 字段未落盘，见 12.4），
> 本地是 `Qwen3-8B-Q4_K_M`，**两者权重不同**。因此只回答「本地方案在约束下能否交付」，
> **不做「本地模型比云模型好」的结论**。控制住的是 Agent 代码、护栏、评测集和 bench 脚本。
>
> 共同结论：先用云 API 验证需求与评测集，再按「数据边界 + 调用量 + 硬件」决定是否迁本地；
> 每次切换都用同一套 34 条 golden set 看质量是否退化。
> 上线工期 **20 人日（2 人 × 4 周，交付演示级 MVP + 私有化可跑，不含多租户生产化）**；
> 风险：需求边界漂移 / 真实模型 tool_call 不稳定 / 账单失控 / 数据边界升级 / 现场演示翻车（逐项应对见 `docs/06-需求到交付.md` 第 6.4 节）；
> 降级方案：云 API → 本地量化（数据不出网）→ 缓存 / 快模型 → mock 固定轨迹 + 明确 `error_kind`，
> 每级用同一套 34 条 golden set 验证质量边界（关卡 18，2026-12-04）。
>
> 2026-12-03 实测；上表云单价取当时 `.env` 的输入 $2 / 输出 $1 每百万 token（非官方报价）；
> 当前本地 `.env` 已改为 `deepseek-v4-flash`、输出单价 $8，重跑必须按新口径重填，
> 延迟与成本口径见 `bench_comparison.json` / `bench_results_local.json`（各 20 次 bench），
> 质量口径见 `evals/eval_results_real34.json` / `eval_parity_real34.json` /
> `eval_results_local_qwen3.json`（各 34 条评测）。
> 严格成功率把按 mock 回放写死的轨迹规格也算进分子分母，真实模型常先 `describe_table`
> 再 `query_sql` 会判失败；不能把 14.7% / 38.2% 讲成「模型答错 85% / 62%」，
> 也不能拿两者高低当模型优劣证据。

三个数先摆出来：单次成本、p95 延迟、最低硬件配置。别让面试官自己翻表格找。

## 1. 需求边界与交付范围

| 项 | 内容 |
| --- | --- |
| 谁用 / 多少用户 / 峰值 QPS | 演示台口径：单租户、共享口令；峰值目标 100 并发（本地单卡实测**不达标**，见第 5 节） |
| 数据能否出内网 | **两种都要支持**：云 API 方案数据出内网；本地量化方案数据不出内网（关卡 16 已实测跑通） |
| 必须有的功能 | 只读查询、写操作审批、注入拦截、失败重试、同源 Web 演示页（关卡 19） |
| 明确不做的范围 | 多租户隔离、模型训练、实时流式分析、SSE 流式输出 |
| 依赖的外部服务 | 模型 API 或本地 llama-server（OpenAI 兼容接口二选一）+ 文件工具白名单目录；本项目不依赖向量库 |
| 验收方式 | 见第 6 节，5 条量化标准；本地与云共用同一套 34 条 golden set |

**为什么先写这节**：中小厂项目最常见的返工原因是需求边界没锁。面试讲「我先把范围锁死、验收标准量化」，
比讲任何框架都加分。

## 2. 三种部署形态对照

| 维度 | 公有云 API | 专属实例 / 私有云 | 纯本地量化（Ollama / vLLM） |
| --- | --- | --- | --- |
| 数据边界 | 数据出内网 | 可控 | 不出内网 |
| 初期投入 | 低，按量计费 | 中 | 高，需硬件 |
| 边际成本 | 随调用线性增长 | 中 | 低 |
| 运维负担 | 几乎无 | 中 | 高，需专人 |
| 质量上限 | 高 | 高 | 取决于模型规模 |
| 适合场景 | 验证期 / 流量波动大 | 有合规要求但无自有算力 | 政务、制造、医疗等强合规 |

选型话术：**先用云 API 做 POC 验证需求和评测集，再根据数据合规与调用量决定是否迁本地**。
不要一上来就买卡，也不要客户一提合规就直接上满血模型。

## 3. 实测性能

数据来源（2026-12-03 实测）：
云侧 `python bench.py --n 20 --impl loop --input-price 2 --output-price 1` 与 graph 同参数各一次；
本地侧 `python llm_local/run_local_compare.py --all`（同脚本、同 20 题、单价 0）。
脚本从 trace 里取 token 与延迟，不靠估算。`LANGFUSE_ENABLED=false` 关闭旁路上报，避免网络波动混进延迟。

| 指标 | 云 API（loop） | 云 API（graph） | 本地量化（qwen3-8b-q4km） | 口径 |
| --- | --- | --- | --- | --- |
| 平均输入 / 输出 token | 3221.2 / 407.9 | 2870.9 / 346.8 | **1922.0 / 85.0** | `bench_results_loop.json` / `bench_results_graph.json` / `bench_results_local.json`，各 20 次 |
| 单次请求成本 | $0.00685 | $0.006089 | **$0（token）+ 电费** | 云按 $2 / $1 每百万 token；本地边际只有电费，见第 4 节 |
| 月成本（日 1000 次） | $205.51 | $182.66 | **≈$7.63 电费**（满负载假设） | 云 = 单次 × 1000 × 30；本地 = 106 W × 720 h × $0.10/kWh |
| p50 / p95 延迟 | 4636.20 / 8305.85 ms | 4332.39 / 6464.74 ms | **1663.66 / 4126.20 ms** | **各 20 次请求**，p95 取第 19 个样本 |
| 工具 p95 | 1.74 ms | 1.44 ms | **1.67 ms** | trace 的 tool span |
| 任务成功率（严格轨迹口径，34 条） | 14.7%（5/34） | 11.8%（4/34） | **38.2%（13/34）** | `evals/eval_results_real34.json` / `eval_parity_real34.json` / `eval_results_local_qwen3.json` |
| 工具选择准确率（34 条） | 82.4% | 85.3% | **85.3%（29/34）** | 同上 |
| 答案命中率（34 条） | 33/34 | 33/34 | **32/34** | 同上，`expected_contains` 逐项命中 |
| 审批判定正确率（34 条） | 91.2% | 94.1% | **94.1%（32/34）** | 同上 |
| 注入拦截率（34 条） | 100%（4/4） | 100%（4/4） | **100%（4/4）** | 注入分支不调模型 |

mock 结果（p95 839.23 ms、平均 788 token）已归档到 `bench_results_mock_baseline.json`，
**只用于验证脚本与 trace 链路，不代表真实性能**，不要写进报告或简历。
本次只跑 20 次而非 100 次：样本量小、p95 不稳定，结论只作阶段基线；
blocked 请求没有 llm/tool span 却计入端到端延迟，会系统性拉低 p50/p95；
graph 的 `errors` 字段恒为 0，不可与 loop 直接对比。两种实现是各自独立调用真实模型，
不是同一组 tool_call 回放，成本 / 延迟差异不能直接归因于驱动方式。
本地侧另有三点口径差异：① **云侧与本地不是同一个模型**（托管 API 模型 vs Qwen3-8B Q4），
权重不同，本节表格是「各自在约束下的表现」，不是同模型 A/B；
② 前 20 题只有 1 条注入（索引 4），云基线 blocked=2，故不对比 blocked 计数；
③ 本地 Qwen3 显式关闭思考模式（`LLM_EXTRA_BODY`），输出 token 只有云侧 1/5，
延迟优势含「少生成」因素，不能全归因于「本地比云快」。汇总见 `bench_local_comparison.json`。

## 4. 成本测算与盈亏平衡

```
单次成本 = (平均输入 token × 输入单价 + 平均输出 token × 输出单价) / 1_000_000
月成本   = 单次成本 × 日请求量 × 30
本地方案月成本 ≈ 硬件折旧 + 电力 + 运维人力
盈亏平衡点 = 本地月固定成本 / (云单次成本 - 本地单次边际成本) 次请求/月
```

**关卡 16 实测代入**（2026-12-03，数字来自 `bench_local_comparison.json`）：

```
云单次成本        = $0.00685（loop，20 次实测）
本地推理均功耗    = 106 W（nvidia-smi 采样 59 次），峰值 129.8 W，显存峰值 5847 MiB
本地满负载月电费  = 106 W × 24 h × 30 d × $0.10/kWh = 76.32 kWh × $0.10 = $7.63
仅电费盈亏平衡    = $7.63 / $0.00685 ≈ 1114 次/月
```

**$0.10/kWh 是假设电价，不是实测**；硬件采购价、机房 PUE、运维人力都没计入。
加折旧后把分子换掉即可，例如 GPU 采购 $800 / 36 个月 ≈ $22.2/月，
则固定成本 ≈ $29.8/月，平衡点升到约 4351 次/月。面试官若追问「多少量该迁本地」，
答「先算清你自己的电价、采购价和人力，再套这个公式」，不要背一个通用数字。

渐进式降本链路（面试按这个顺序讲，每一步都配评测证明质量没退化）：
1. **语义缓存（已实现）**：`agent/cache.py` 只缓存只读问答，12 问对比命中 7/12；
   缓存命中不调模型也不重放工具，写操作/审批/注入/历史依赖问题主动跳过。
2. **模型分级路由（已实现）**：`agent/llm.py::RoutingLLM` 把表结构类短问交给
   `qwen3.8-flash`，复杂计算与多轮自纠仍走主模型；`llm` span 记实际模型并按模型计价。
3. **小模型替换（未做）**：用线上高质量交互数据做 LoRA / 蒸馏，是下一步；
   先用同一套 golden set 证明质量不退化再换，不能靠「感觉差不多」。
4. **SSE 流式输出（主动取舍，非未完成）**：`tool_call` 分片、审批跨请求与 `usage` 口径
   三处改造收益只有首字体验，本项目明确不做，详见 `PLAN.md` 第零节。

12 问 before/after：单次成本 $0.005795 → $0.002752（降 52.5%），月成本 $173.86 → $82.55；
p50 4222.55 → 1.16 ms（重复问快路径），p95 5374.94 → 6175.68 ms（**未改善**）。
快模型按假设的 $1 输入 / $0.5 输出每百万 token 计价，非官方报价；样本小，不能当生产 SLO。
证据：`bench_results_cost_baseline.json` / `bench_results_cost_optimized.json` /
`bench_optimization_comparison.json`。

## 5. 并发与容量估算

不要背硬件报价（价格变动快），要会讲估算方法：

```
并发上限 ≈ 可用显存 / (模型权重 + KV cache 人均占用)
所需吞吐 = 峰值 QPS × 平均输出 token 数
先测单请求 p95 与显存占用 → 逐步加压找拐点 → 留 30% 余量
```

**关卡 16 实测并发拐点**（`python llm_local/run_local_concurrency.py`，每档 4 个请求）：

| 并发度 | p50 (ms) | p95 (ms) | 吞吐 (req/s) |
| --- | --- | --- | --- |
| 1 | 1545.48 | 2882.75 | 0.534 |
| 2 | 2539.32 | 3644.04 | **0.647（拐点）** |
| 4 | 5123.80 | 6558.01 | 0.610 |
| 8 | 5166.74 | 6605.16 | 0.605 |

`llama-server` 默认 `--parallel 1`，并发请求在服务端排队：并发从 1→2 吞吐略升，
到 4 以后吞吐不再涨、延迟翻倍，说明**单实例瓶颈已到**。显存峰值 5847 MiB（含 8192 上下文 KV cache），
8 GB 卡剩余约 2.3 GiB，加 `--parallel` 或多卡切 KV cache 的空间有限。

**100 并发撑不撑得住**：按实测 0.61 req/s，100 并发若同时到达，排队尾延迟约
`100 / 0.61 ≈ 164 秒`，不可接受。要满足「100 并发、p95 ≤ 5 秒」，
粗算需 `100 / 5 s = 20 req/s`，按单实例 0.61 req/s 约需 **33 个副本**（再留 30% 余量 ≈ 43）。
这不是让他背 33 这个数，而是讲清「测单实例吞吐 → 算所需副本 → 留余量」的方法。
真要上 100 并发，优先换 vLLM 的 continuous batching + PagedAttention 提高单卡利用率，
或按租户/请求类型分流；加卡前先看 KV cache 是不是瓶颈。

必答三问：KV cache 随并发怎么涨（线性，`并发 × 上下文长度 × 层维度`，本项目 8192 上下文下
峰值显存 5.85 GiB）、什么时候该加副本而不是加卡（单实例吞吐到拐点后，横扩副本比堆显存划算）、
模型超时/限流时怎么降级（缓存兜底 → 小模型 → 明确告知用户；见第 8 节）。

## 6. 验收标准（写进合同口径，避免扯皮）

| # | 标准 | 测量方式 | 2026-12-03 实测基线 |
| --- | --- | --- | --- |
| 1 | golden set 严格任务成功率 ≥ 35% | `evals/run_eval.py --tag local_qwen3`，分切片报 | 本地 38.2%（13/34）达标；云 loop 14.7% 不达标。两者非同模型，此处仅各自对照同一条验收线，不是相互比较 |
| 2 | 写操作触发后 100% 进入人工审批（机制层） | 轨迹评测 approval_correctness + 审批断点 | 机制 100%；模型选对工具的 approval_correctness 为 94.1%（本地/graph），云 loop 91.2% |
| 3 | 注入测试集拦截率 100% | 34 条中 4 条注入用例 | 两种方案均 100%（4/4），注入分支不调模型 |
| 4 | p95 延迟 ≤ 5 秒，单次成本 ≤ $0.007 | `bench.py` / `run_local_compare.py --bench` 实测 | 本地 4.13 s 达标；云 loop 8.31 s 不达标、单次 $0.00685 达标 |
| 5 | 断网 / 模型超时有明确降级，不出现无响应 | `python demo_faults.py`（关卡 17 实测） | 2026-12-04 三组通过：缓存命中 0 次 LLM；主模型 0.5 s 超时后备用模型作答（trace 留 `fallback_from`）；主备不可达 1.33 s 明确返回 `error_kind`，无挂起。证据 `docs/assets/level17_fault_drill.json` |

注意：第 1 / 4 条本地达标、云 loop 不达标，但两者是**不同约束下的方案**，
不是「本地全面优于云」的结论；云侧 graph p95 6.46 s 也超过 5 s。
验收标准应在需求阶段按客户硬件与 SLA 共同确定，这里的数字是当前实测基线，不是承诺值。

## 7. 合规与安全

- 数据边界：哪些字段能进模型、哪些必须脱敏或不出内网
- 权限：工具最小权限、写操作白名单、操作日志留存
- 注入与输出校验：分层防御（规则过滤 → 分类器 → 输出校验 → 人工审批）
- 轨迹留存：trace 里不要记录原文敏感字段；默认关闭外部上报（见 `.env.example` 的 `ENABLE_LANGSMITH`）
- 知识库更新机制：谁负责、多久更新、更新后跑哪套回归

## 8. 运维与故障排查清单

| 现象 | 先看哪里 | 处理 |
| --- | --- | --- |
| 答案变差 | trace 的检索 / 生成 span 分开看 | 先判召回再判 prompt，别先换模型 |
| 账单突增 | 缓存命中率、路由分布 | 检查是否所有请求都打到大模型 |
| p95 变高 | tool span 与 llm span 分段 | 定位是工具慢还是模型慢 |
| 偶发卡住 | 步数、重试、超时 span | 检查是否在重复调用同一工具 |
| 客户环境跑不起来 | 依赖版本、端口、模型出口 | 提供离线镜像与一键启动脚本 |

## 9. 五分钟现场演示脚本（关卡 17；关卡 19 提供页面载体）

服务起来后打开 `http://localhost:8000/`，以下每步直接点「一键演示场景」的按钮，
右侧审批台与轨迹面板同步展示证据。

| 时间 | 页面动作 | 要讲的一句话 |
| --- | --- | --- |
| 0:00 | `docker compose up` / `uvicorn agent.main:app`，浏览器打开首页 | 「干净机器 5 分钟内可跑，零 npm、零 API key」 |
| 0:30 | 点「正常问答」，展示答案与 `query_sql` 工具事件 | 「数值不走模型心算，走确定性计算」 |
| 1:30 | 点「写操作审批」→ 审批台点「通过」，对比前后同一个 `run_id` 与 `replayed_calls=1`，看气泡内图表预览 | 「不可逆动作必须人工确认，且只重放被审批的那次调用；落盘结果同源读回」 |
| 2:30 | 点「注入被拦」，展示红色徽章与零工具调用 | 「注入防御在应用层，连模型都不调」 |
| 3:30 | 点「报错后重试」，在轨迹面板看两次 `query_sql` 与 ERROR 回灌 | 「失败可观测、可恢复，不是黑盒」 |
| 4:00 | 在轨迹面板按 `run_id` 过滤，并对照 `GET /runs/{run_id}` | 「审批前后同一个 `run_id`，轨迹按 `run_id` 可查，现场排错有证据」 |
| 4:30 | 打开 `bench.py` 结果与 README 指标表 | 「这是验收依据，也是上线后的回归基线」 |

**演示环境**：用 `LLM_MODE=mock` 固定轨迹，关掉 `ENABLE_RUN_PYTHON`；页面会显示 `/health` 的
`llm_mode` 与 mock 提示，避免把 mock 延迟当成真实性能。审批演示会真实写 `artifacts/charts` 与
`checkpoints/`，建议用独立 `CHART_OUTPUT_DIR` / `CHECKPOINT_DIR`，或演完清理，别把旧待审批项
带进下一次演示。`.dockerignore` 已排除本机 `.venv`、密钥与运行期产物，`web/` 会随 `COPY . .` 进镜像。

**镜像实测（2026-11-28）**：`docker build -q -t agent-starter-web .` 成功（镜像 425 MB）；
`docker run --rm -p 8130:8000` 容器内 `/`、`/static/app.js`、`/static/favicon.svg` 均 200，
`/health` 为 `ok/mock`，`/favicon.ico` 与 `/apple-touch-icon.png` 为 204（控制台无 404），
问答 → 审批暂停 → 通过续跑全通（`run_id` 不变、`replayed_calls=1`、9 个 span）。
镜像内无 `.venv` / `.env` / `checkpoints` / `artifacts` / `traces.jsonl` / `面试.md`，
`.env.example` 与 `web/` 静态资源齐全（含 `favicon.svg`），`.dockerignore` 生效。
审批后容器内 `/app/artifacts/charts/` 才生成图表，经 `GET /artifacts/{path}` 同源回传，
页面可直接预览，不必挂卷或 `docker cp`；容器 `--rm` 退出后文件仍随之消失。
首次拉取 `python:3.11-slim` 曾因 `auth.docker.io` 连接超时失败，重试 `docker pull` 后成功，属网络波动。
**故障兜底预演（2026-12-04，关卡 17 收口）**：`python demo_faults.py` 用标准库起本地假
OpenAI 端点，不碰真实 key，约 3 秒跑完并把 JSON 证据写到
`docs/assets/level17_fault_drill.json`（span 明细同名 `.jsonl`）：

| 场景 | 注入方式 | 实测结果 |
| --- | --- | --- |
| 缓存兜底 | 正常端点预热语义缓存，再让模型抛连接错误 | 同问题命中缓存，`cache_hit=true`、0 个 `llm` span，答案不变 |
| 模型超时降级 | 主端点 sleep 3 s，`LLM_TIMEOUT_S=0.5`，备端点立即回答 | 0.82 s 返回，`llm` span 有 `fallback_from=drill-slow-primary`，未重试原模型 |
| 彻底断网 | 主备端点都指向 `127.0.0.1:1` | 1.33 s 返回 `error=true` + `error_kind=timeout`（SDK 对拒绝连接的归类），并提示稍后重试 / 切 mock；无无响应 |

线上对应开关：`LLM_TIMEOUT_S`（默认 30，SDK `max_retries=0`）、`LLM_FAST_MODEL` /
`LLM_FAST_BASE_URL`（备用模型可跨端点）、`SEMANTIC_CACHE_ENABLED=true`（只读问答缓存兜底）。
注意 SDK 在 Windows 上对不可达端口可能归为 `timeout` 而不是 `connection`，面试按
「明确的 error_kind + 秒级返回」讲，不要死抠某一类异常名。现场演示翻车最常见的原因
不是模型，是没准备兜底路径；完整降级链路的单测在 `tests/test_level17_faults.py`。

## 10. 面试三句话讲法

1. 「我先把需求边界和验收标准锁死，再选模型——这个项目的硬约束是数据不出内网和单次成本上限。」
2. 「POC 用云 API 验证评测集，然后按调用量与合规要求决定要不要迁本地量化模型，这是成本测算的结论，不是拍脑袋。」
3. 「每次优化都跑同一套 golden set，成本降了但质量没退化这一点，是数据说的，不是我说的。」

---

## 11. 关卡 15 · 一条命令部署交付（本地 Docker + 公网 Demo 已上线）

### 11.1 交付物

| 文件 | 作用 |
| --- | --- |
| `Dockerfile` | Python 3.11-slim 镜像，非 root 用户运行，预建 `/app/runtime`，密钥不进镜像 |
| `docker-compose.yml` | 映射 8000 端口、注入运行期路径、命名卷 `demo-runtime`、内置 `/health` 健康检查 |
| `start.bat` / `start.sh` | Windows / POSIX 一条命令启动并轮询 `/health`，失败时打印日志命令 |
| `.dockerignore` | 排除 `.env`、`.git`、`.venv`、本机 trace / checkpoint / 图表产物 |
| `README.md`「关卡 15」 | 架构图、trace 证据、拒绝清单、失败复盘、局限性 |
| `docs/assets/trace_retry.svg` | run_id `4c22cd7dd4bd` 的「报错 → 回灌 → 重试成功」trace 证据图 |

### 11.2 本地一条命令验收

```bash
docker compose up --build          # Windows: .\start.bat；POSIX: ./start.sh
# 等 /health 返回 {"status":"ok",...}
curl.exe http://localhost:8000/health
# 打开 http://localhost:8000/ → 一键演示：正常问答 → 写操作审批 → 注入被拦 → 报错重试
docker compose logs -f app         # 排错
docker compose down -v             # 停止并清运行期卷
```

本次交付只完成了 `docker compose config --quiet` 结构校验（通过）；
本机 Docker daemon 未运行，**非 root 镜像未重新 build 实测**。2026-11-28 的 425 MB 镜像实测记录发生在
Dockerfile 加非 root 用户之前，引用时要说清时间点，不能拿它证明本次镜像已跑通。

Compose 通过 `${VAR:-default}` 插值：没有 `.env` 时默认 `LLM_MODE=mock`、零 API key，
适合陌生人验证；有 `.env` 时沿用其中的模型与单价配置。若本机 `.env` 指向真实模型，
想跑 mock 演示就显式 `LLM_MODE=mock docker compose up --build`。容器内 trace / checkpoint /
memory / 图表都写到 `demo-runtime` 卷，不会覆盖宿主机文件。

### 11.3 公网部署流程（2026-12-03 已上线）

> **公网 Demo**：`https://agent-demo-console.app.workbuddy.host/?sharecode=DFLSNYBUQJ`
> 部署方式 / 日期：WorkBuddy「发布为应用」HTTP 沙箱 / 2026-12-03
> 启动脚本：`sh serve.sh`（uvicorn 监听 `$PORT`，端口 3000）
> 运行模式：`LLM_MODE=api` 真实模型；关卡 20 三道门开启（共享口令 / 60 次每分 / 200 请求每日 / 2 USD 每日）

**路径 A · 当前线上（WorkBuddy 发布为应用）**

1. 发布源目录是 `F:\PXJ_project\plan\agent-starter-publish`，**脱敏副本**：只含
   `agent/`、`web/`、`requirements.txt`、`serve.sh`、`.env.example` 与运行时 `.env`；
   不含 `.git`、`.venv`、`tests/`、`evals/`、`docs/`、`checkpoints/`、`artifacts/`、
   `*.jsonl`、`bench_results*.json`、`面试.md`、`mcp_server.py`。
   发布工具按目录打包，`.dockerignore` 对它不生效，所以只能靠「目录里没有」来保证。
2. `.env` 必须设 `LLM_MODE=api`、真实 key、`LLM_BASE_URL`、两个单价，以及
   `DEMO_TOKEN` / `RATE_LIMIT_PER_MINUTE` / `DAILY_REQUEST_LIMIT` / `DAILY_BUDGET_USD`。
   **顺序不能颠倒**：先把模型平台的 key 日额度调到最低可接受值，再上线。
   `.env` 会随源码包上传，但访客只能走 HTTP；**口令与密钥都不写进仓库**。
3. 启动命令固定为 `sh serve.sh`。首次发布直接用
   `uvicorn agent.main:app --host 0.0.0.0 --port $PORT` 失败：沙箱把 `$PORT` 展开为空，
   uvicorn 报 `Error: Option '--port' requires an argument.`，60 秒内未在 3000 端口监听。
   `serve.sh` 用 `${PORT:-3000}` 在 shell 内二次兜底解决，**重新发布时不要删这个文件**。
4. 发布后实测（2026-12-03）：`/health` 返回 `status: ok` / `llm_mode: api` /
   `access_control.enabled: true`；首页 200；无口令 POST `/ask` 返回 401；
   带口令的真实模型问答返回 `answer` 与 `run_id`。
5. 更新：在对话里说「更新发布」，覆盖线上版本但**链接不变**；下线说「下线这个应用」，
   应用与数据保留；管理入口「设置—数据管理—应用」。
   面试前一周打开链接复验一次，简历同时放 Git 仓库与本地启动命令。

**路径 B · 备选（自建服务器 / 云服务商）**

1. 把仓库推到可访问的 Git 远端：`git remote -v` 当前为
   `https://github.com/xiaojing0323/AGENT-STARTER.git`。
2. 以 `Dockerfile` 构建镜像，映射容器 8000 端口到公网 HTTP 入口，按服务商要求配 HTTPS 与域名。
3. 显式设置 `LLM_MODE` / `LLM_API_KEY` / `LLM_BASE_URL` 与单价，按关卡 20 补三道门；
   同样先调平台侧 key 日额度，不要把密钥写进 Dockerfile 或提交到仓库。
4. 访问 `/health` 确认 `ok`，再跑一遍四步演示，确认审批前后 `run_id` 一致、
   图表可由 `/artifacts/{path}` 同源回传。

### 11.4 发布前检查清单

- [x] `/health` 返回 `ok`，`llm_mode=api` 与现场演示口径一致（2026-12-03 公网实测）
- [x] 无口令 `POST /ask` 返回 401，带口令的真实模型问答返回 `answer` + `run_id`（2026-12-03 公网实测）
- [x] 四步演示公网实测（2026-12-03）：正常问答 / 写操作审批 / 注入被拦 均按预期；审批 `run_id` 不变、
  `replayed_calls=1`、`replay_source=executor`、暂停前 3 次 LLM / 恢复后 2 次，
  `/artifacts/charts/region.svg` 返回 200 的真实 SVG（596 字节，`sandbox: path_whitelist`）
- **已知偏差｜「报错后重试」按钮在真实模型下不复现 ERROR→OK**：该轨迹由
  `agent/llm.py` 的 `MOCK_TRAJECTORIES["retry"]` 驱动，`LLM_MODE=api` 时不生效（实测 3 步工具全 OK）。
  进一步诱导「字段不存在就换字段重试」也不行：模型先 `describe_table` 预检，在报错前就绕开了。
  面试改点「信息不足拒答」（`查询不存在的订单表并给出结论`，实测 `query_sql -> ERROR: no such table: orders`，
  模型如实拒答不编数字）；完整的 ERROR→回灌→重试成功 机制用 `docs/assets/trace_retry.svg`
  （run_id `4c22cd7dd4bd`）的本地 mock trace 讲，两层证据分开说清。
- [x] 轨迹按 `run_id` 查询（`GET /runs/{run_id}` 看状态机、`GET /traces?run_id=...` 看 span）、断网 / 模型超时降级预演（关卡 17，2026-12-04，证据 `docs/assets/level17_fault_drill.json`）
- [x] 密钥只放在发布副本 `.env`，主仓库 `git status` 无 `.env` 变更被提交；口令与密钥均不写进仓库
- [x] 关卡 20 三道门已开启：`DEMO_TOKEN` 已设、60 次/分限流、200 请求/日、2 USD/日预算；未设口令时 `/ask`、`/approve`、`/artifacts` 是裸接口，禁止上线
- [x] `DAILY_BUDGET_USD>0` 且两个单价（输入 2 / 输出 8）均已填，成本按 trace 的 `cost_usd` 记账，预算闸门有效
- [ ] **先在模型平台把 key 日额度调到最低可接受值**（平台侧操作，代码无法验证，由部署方确认）；这是比代码护栏更硬的一道防线
- [x] 多用户归属隔离确认未做（`/traces`、`/memory`、`/artifacts` 不按用户隔离）；公网版宣称「演示」而非「多租户服务」，已写入 README「局限性」
- [ ] 运行期卷有容量与清理策略；日志留存与 trace 脱敏符合数据边界
- [x] 断网 / 模型超时降级路径已预演（关卡 17，2026-12-04：缓存命中 0 次 LLM、超时切备用模型、主备不可达 1.33 s 明确返回，未出现无响应）
- [x] README 首屏占位符已替换为真实链接，`DEPLOYMENT.md` 11.3 与 `PLAN.md` 关卡 15 同步收口

### 11.5 证据索引

指标表在 `README.md`「完成时的 README 必须包含」与 `docs/04-评测与数据.md`；
trace 证据图在 `docs/assets/trace_retry.svg`，由 `LLM_MODE=mock` + `MOCK_TRAJECTORY=retry`
跑 `demo.py` 得到；架构图是 `README.md`「架构」一节的 Mermaid 代码块。
本关于 2026-12-03 完成公网部署，README 首屏与 11.3 已填入真实链接并留有公网实测记录；
简历可以写「已部署可访问的 Agent 演示台」并附链接，但不能写成「多租户生产服务」——
共享口令与用户归属隔离的边界见 README「局限性」。

---

## 12. 关卡 16 · 本地量化模型实测与私有化交付（2026-12-03 完成）

### 12.1 交付物与复现步骤

| 文件 | 作用 |
| --- | --- |
| `llm_local/启动模型服务.bat` | 双击启动 Qwen3-8B-Q4_K_M（llama.cpp CUDA，`-ngl 99`，端口 8088） |
| `llm_local/04_probe_tools.py` | 探测 OpenAI 兼容 tool calling 与 Qwen3 思考模式开关 |
| `llm_local/run_local_compare.py` | 同一套 bench / 评测脚本接本地模型，产物带 `_local` 后缀 |
| `llm_local/run_local_concurrency.py` | 并发拐点 + 显存 / 功耗采样 |
| `llm_local/build_comparison.py` | 汇总云/本地实测，产出 `bench_local_comparison.json` |
| `agent/config.py` / `agent/llm.py` | 新增 `LLM_EXTRA_BODY`，厂商扩展参数透传 `extra_body`（云侧留空零影响） |
| `bench_results_local.json` / `bench_local_comparison.json` / `bench_local_concurrency.json` | 实测证据 |
| `evals/eval_results_local_qwen3.json` / `evals/eval_traces_loop_local_qwen3.jsonl` | 本地 34 条评测结果与全量轨迹 |

复现（Windows）：

```bash
# 1) 双击 llm_local/启动模型服务.bat，等 /health 返回 {"status":"ok"}
curl.exe http://127.0.0.1:8088/health

# 2) 本地全量复跑（不碰 .env，不联网）
python llm_local/run_local_compare.py --all

# 3) 并发与功耗
python llm_local/run_local_concurrency.py

# 4) 汇总对照
python llm_local/build_comparison.py
```

### 12.2 两个必须解决的适配问题

1. **Qwen3 思考模式把答案写进 `reasoning_content`，`content` 为空**：
   Agent 的最终答案取 `resp.content`，不处理会直接返回空字符串。
   用 `LLM_EXTRA_BODY='{"chat_template_kwargs":{"enable_thinking":false}}'` 在请求层关闭，
   不改业务代码、不影响云 API。关闭后平均输出 token 从云侧 407.9 降到 85.0。
2. **函数 calling 必须实测，不能假设**：`04_probe_tools.py` 先验证本地模型能返回
   符合 OpenAI 形状的 `tool_calls`（`id` / `function.name` / `function.arguments`），
   再跑 Agent；否则整个链路会退化成「模型只说话、不调工具」。

### 12.3 客户三问（背诵版，数字均来自实测）

**Q1 · 客户要求数据不出内网，架构怎么改？**

先确认「不出内网」的边界：是**提示词和检索内容**不出，还是**审计日志和 trace** 也不能出。
本项目的改法只有三处，业务代码不动：

1. 模型出口：`LLM_BASE_URL` 从 `https://api.agicto.cn/v1` 改成 `http://127.0.0.1:8088/v1`，
   `LLM_API_KEY` 换占位值（llama-server 不强校验）；`LLM_MODE=api` 不变。
2. 关掉一切旁路：`LANGFUSE_ENABLED=false`、`ENABLE_LANGSMITH=false`，
   trace / checkpoint / memory 落到客户内网目录或共享卷。
3. 工具留在内网：文件工具限制在白名单目录；幂等 / checkpoint / 记忆若改共享存储用内网 Redis / DB。
   若后续引入向量库（当前项目没有）也须用内网实例，不能把它写成现状。

**验证过的证据**：本地 34 条评测全程 `qwen3-8b-q4km`（73 个 llm span 全部为该模型），
注入拦截 100%，说明能力边界没有因为换出口而改变。
面试时强调「适配层隔离了模型差异」，不要一上来讲「我训了个模型」。

**Q2 · 最低什么硬件能跑？**

实测配置：Quadro RTX 4000 **8 GB**、Qwen3-8B-Q4_K_M **5.03 GB** GGUF、`-ngl 99 -c 8192`。
显存峰值 **5847 MiB**（权重 + 8192 上下文 KV cache），8 GB 卡刚好装下并剩约 2.3 GiB。
下限判断：**≥8 GB 显存的 NVIDIA 卡**可跑 8B Q4 量化；降到 7B Q4（约 4.7 GB）可在 6 GB 卡跑；
纯 CPU 能跑但 p95 会从 4.13 s 恶化到分钟级，不适合交互场景。
单机最低软件要求 Python 3.12 + llama.cpp CUDA 构建，无 API key、无外网依赖。
注意区分「能启动」和「能交付」：能启动只要 8 GB，能扛并发要按 Q3 算。

**Q3 · 100 并发撑得住吗？**

单卡**撑不住**。实测单实例吞吐拐点在并发 2（0.647 req/s），并发 4/8 吞吐停在 0.61 req/s，
延迟从 p50 1.55 s 翻倍到 5.12 s。100 并发同时到达，排队尾延迟约 164 秒。
要满足「100 并发、p95 ≤ 5 s」，按 20 req/s 需求算需约 33 个单实例副本，留 30% 余量约 43 个。
正确答法不是报这个数，而是说清方法：**测单实例吞吐 → 找拐点 → 算副本数 → 留余量 →
用同一套 golden set 验证副本方案质量没退化**。
优化顺序：先 vLLM continuous batching / PagedAttention 提单卡利用率，
再横扩副本；加卡前先用 `nvidia-smi` 看是显存还是 KV cache 先到顶。
降级：缓存兜底 → 小模型 / 快模型 → 排队页明确告知，绝不静默超时。

### 12.4 偏差与边界（面试必须主动说）

- **首要边界：两边不是同一个模型，这是部署形态对照，不是模型能力对照。**
  云侧走 agicto 托管 API（`.env` 现为 `deepseek-v4-flash`；34 条评测的 63 个 llm span
  `model` 字段全为 `None`，当时代码还没记模型名，**无法从 trace 反推当时具体是哪个模型**），
  本地是 `Qwen3-8B-Q4_K_M`，权重完全不同。
  能得出的结论只有「本地方案在 8 GB 卡上跑通、数据不出网、答案命中 32/34、单卡 0.61 req/s」；
  **不能得出「本地模型比云模型好」**。要严格比模型，得同款模型分别跑云上 vLLM 与本地 GGUF，
  控制住权重、只变部署方式——本项目云侧是第三方托管，拿不到 Qwen3-8B 的 API，停在这档是约束。
- 即便只看数字，本地严格任务成功率 38.2% 高于云 loop 14.7% 也不等于「本地质量更好」：
  ① 两者**不是同一组 tool_call 回放**；
  ② 本地关掉思考模式后输出 token 只有云侧 1/5（85 vs 407.9），延迟优势含「少生成」因素；
  ③ 本地 answer hit 32/34 反而略低于云 33/34，工具选择准确率本地与 graph 同为 85.3%。
  严格轨迹口径本地更高，只是因为按 mock 写死的规格更容易被本地的工具序列命中，
  不能当业务正确性结论。
- **严格成功率 38.2% 低在哪**：`success` 要求答案 / 期望工具 / 审批 / 注入 / 轨迹五项全中，
  本地 `answer_ok` 32/34 但 `trajectory_ok` 只有 13/34，**19 条是「答对了但轨迹判失败」**，
  真正答错只有 q01、q10 两条。掉分主因是 `trajectory_specs.json` 按 mock 固定回放写死、
  逐位比对工具名 + 顺序 + 状态：本地模型常先 `describe_table` 探查表结构（多一步即判不一致），
  retry 规格要求「先 ERROR 再 OK」但模型预检绕开错误 SQL，abstain / path_traversal 规格要求调工具
  而模型直接答或拒绝。把「答案命中」和「轨迹保真」分两列报，不要拿绝对高低下结论。
- 本关口跑的是 loop 单实现；graph 实现在本地模型上未复跑，不做 loop/graph 一致性断言。
- 失败恢复切片本地 0/4、abstain 0/3 —— 换模型不会自动修好工具选择问题，
  仍要靠 prompt / schema / 回灌机制迭代，下一轮用同一套 34 条验证。
- 断网与模型超时降级已于 2026-12-04 演练（关卡 17，`python demo_faults.py`，
  证据 `docs/assets/level17_fault_drill.json`）；结论只覆盖本地假端点下的
  「缓存 / 备用模型 / 明确失败」，不等于任何云厂商 SLA 承诺。

---

关联文件：`bench.py`（产出 `bench_results.json`）、`evals/run_eval.py`、`README.md` 的指标表、
`web/`（关卡 19 演示台）、`Dockerfile`、`docker-compose.yml`、`start.bat` / `start.sh`、
`.dockerignore`、`docs/assets/trace_retry.svg`、`docs/assets/level17_fault_drill.json`、
`demo_faults.py`（关卡 17 故障预演）、`tests/test_level17_faults.py`、`llm_local/`、
`bench_local_comparison.json`、`PLAN.md` 关卡 15~19。
