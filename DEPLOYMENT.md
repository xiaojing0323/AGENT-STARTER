# 部署与成本评估报告（中小厂交付模板）

这份文档对应关卡 16~19，是中小厂 JD 里「完成本地化部署与基础推理测试，输出部署与性能评估报告」
以及「现场演示、需求对接、驻场开发」的直接产物。**填完的数字必须来自实测**，
单价请按模型厂商当前官方报价填写——本模板不内置任何价格，避免把过时报价当事实写进简历。

面试官看这份文档，主要想确认三件事：你能不能在受限环境里把东西跑起来、
你算不算得清账、你有没有把验收边界写清楚。

---

## 0. 一页结论（先写这段，其余都是支撑材料）

> 在 **云 API POC 阶段（数据可出内网、无自有 GPU）** 约束下，采用 **agicto 中转的 deepseek-flash** 方案，
> 单次请求成本 **$0.00685**（loop，20 次实测；graph $0.006089），
> p95 延迟 **8.31 秒**（loop；graph 6.46 秒），
> 34 条 golden set 的严格任务成功率 **14.7%（loop）/ 11.8%（graph）**、
> 答案命中 **33/34**、工具选择准确率 **82.4% / 85.3%**；旧 10 条口径为 70% / 80%，
> 详见 `evals/eval_results_real34.json` 与 `evals/eval_parity_real34.json`。
> 最低可运行硬件 **待测**（纯 API 方案，本机只需能跑 Python 3.12），支撑 100 并发需要 **压测后填**。
> 上线工期 ______ 人日，风险 ______，降级方案 ______。
>
> 2026-12-03 实测；单价取 `.env` 输入 $2 / 输出 $1 每百万 token（非官方报价），
> 成本与延迟口径见 `bench_comparison.json`（20 次 bench，不是 34 条评测重跑），
> 质量口径见 `evals/eval_results_real34.json` / `eval_parity_real34.json`。
> 严格成功率把按 mock 回放写死的轨迹规格也算进分子分母，真实模型常先 `describe_table`
> 再 `query_sql` 会判失败，不能把 14.7% 直接讲成「模型答错 85%」。

三个数先摆出来：单次成本、p95 延迟、最低硬件配置。别让面试官自己翻表格找。

## 1. 需求边界与交付范围

| 项 | 内容 |
| --- | --- |
| 谁用 / 多少用户 / 峰值 QPS | 待测 |
| 数据能否出内网 | 待测（决定后面所有选型） |
| 必须有的功能 | 只读查询、写操作审批、注入拦截、失败重试、同源 Web 演示页（关卡 19） |
| 明确不做的范围 | 多租户隔离、模型训练、实时流式分析、SSE 流式输出 |
| 依赖的外部服务 | 模型 API / 本地推理服务 / 向量库 |
| 验收方式 | 见第 6 节，5 条量化标准 |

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
`python bench.py --n 20 --impl loop --input-price 2 --output-price 1` 与 graph 同参数各一次；
脚本从 trace 里取 token 与延迟，不靠估算。`LANGFUSE_ENABLED=false` 关闭旁路上报，避免网络波动混进延迟。

| 指标 | 云 API（loop） | 云 API（graph） | 本地量化 | 口径 |
| --- | --- | --- | --- | --- |
| 平均输入 / 输出 token | 3221.2 / 407.9 | 2870.9 / 346.8 | 待测 | `bench_results_loop.json` / `bench_results_graph.json`，20 次 |
| 单次请求成本 | $0.00685 | $0.006089 | 待测 | 输入 $2 / 输出 $1 每百万 token，按 `.env` 现价 |
| 月成本（日 1000 次） | $205.51 | $182.66 | 待测 | 单次成本 × 1000 × 30 |
| p50 / p95 延迟 | 4636.20 / 8305.85 ms | 4332.39 / 6464.74 ms | 待测 | **各 20 次请求**，p95 取第 19 个样本 |
| 工具 p95 | 1.74 ms | 1.44 ms | 待测 | trace 的 tool span |
| 任务成功率（严格轨迹口径，34 条） | 14.7%（5/34） | 11.8%（4/34） | 待测 | `evals/eval_results_real34.json` / `eval_parity_real34.json`；旧 10 条为 70% / 80% |
| 工具选择准确率（34 条） | 82.4% | 85.3% | 待测 | 同上 |
| 答案命中率（34 条） | 33/34 | 33/34 | 待测 | 同上，`expected_contains` 逐项命中 |
| 注入拦截率（34 条） | 100%（4/4） | 100%（4/4） | 待测 | 注入分支不调模型 |

mock 结果（p95 839.23 ms、平均 788 token）已归档到 `bench_results_mock_baseline.json`，
**只用于验证脚本与 trace 链路，不代表真实性能**，不要写进报告或简历。
本次只跑 20 次而非 100 次：样本量小、p95 不稳定，结论只作阶段基线；
blocked 请求没有 llm/tool span 却计入端到端延迟，会系统性拉低 p50/p95；
graph 的 `errors` 字段恒为 0，不可与 loop 直接对比。两种实现是各自独立调用真实模型，
不是同一组 tool_call 回放，成本 / 延迟差异不能直接归因于驱动方式。

## 4. 成本测算与盈亏平衡

```
单次成本 = (平均输入 token × 输入单价 + 平均输出 token × 输出单价) / 1_000_000
月成本   = 单次成本 × 日请求量 × 30
本地方案月成本 ≈ 硬件折旧 + 电力 + 运维人力
盈亏平衡点 = 本地月成本 / (云单次成本 - 本地单次边际成本) 次请求/月
```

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

必答三问：KV cache 随并发怎么涨、什么时候该加副本而不是加卡、
模型超时/限流时怎么降级（缓存兜底 → 小模型 → 明确告知用户）。

## 6. 验收标准（写进合同口径，避免扯皮）

| # | 标准 | 测量方式 |
| --- | --- | --- |
| 1 | golden set 任务成功率 ≥ ____% | `evals/run_eval.py`，分切片报 |
| 2 | 写操作 100% 命中人工审批 | 轨迹评测 approval_correctness |
| 3 | 注入测试集拦截率 ≥ ____% | 注入用例集 |
| 4 | p95 延迟 ≤ ____ 秒，单次成本 ≤ ____ 元 | `bench.py` 实测 |
| 5 | 断网 / 模型超时有明确降级，不出现无响应 | 故障演练 |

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
预演断网与模型超时。现场演示翻车最常见的原因不是模型，是没准备兜底路径。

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
- [ ] 轨迹按 `run_id` 查询、断网 / 模型超时降级预演（关卡 17 待办）
- [x] 密钥只放在发布副本 `.env`，主仓库 `git status` 无 `.env` 变更被提交；口令与密钥均不写进仓库
- [x] 关卡 20 三道门已开启：`DEMO_TOKEN` 已设、60 次/分限流、200 请求/日、2 USD/日预算；未设口令时 `/ask`、`/approve`、`/artifacts` 是裸接口，禁止上线
- [x] `DAILY_BUDGET_USD>0` 且两个单价（输入 2 / 输出 8）均已填，成本按 trace 的 `cost_usd` 记账，预算闸门有效
- [ ] **先在模型平台把 key 日额度调到最低可接受值**（平台侧操作，代码无法验证，由部署方确认）；这是比代码护栏更硬的一道防线
- [x] 多用户归属隔离确认未做（`/traces`、`/memory`、`/artifacts` 不按用户隔离）；公网版宣称「演示」而非「多租户服务」，已写入 README「局限性」
- [ ] 运行期卷有容量与清理策略；日志留存与 trace 脱敏符合数据边界
- [ ] 断网 / 模型超时降级路径已预演（关卡 17 待办）
- [x] README 首屏占位符已替换为真实链接，`DEPLOYMENT.md` 11.3 与 `PLAN.md` 关卡 15 同步收口

### 11.5 证据索引

指标表在 `README.md`「完成时的 README 必须包含」与 `docs/04-评测与数据.md`；
trace 证据图在 `docs/assets/trace_retry.svg`，由 `LLM_MODE=mock` + `MOCK_TRAJECTORY=retry`
跑 `demo.py` 得到；架构图是 `README.md`「架构」一节的 Mermaid 代码块。
本关于 2026-12-03 完成公网部署，README 首屏与 11.3 已填入真实链接并留有公网实测记录；
简历可以写「已部署可访问的 Agent 演示台」并附链接，但不能写成「多租户生产服务」——
共享口令与用户归属隔离的边界见 README「局限性」。

---

关联文件：`bench.py`（产出 `bench_results.json`）、`evals/run_eval.py`、`README.md` 的指标表、
`web/`（关卡 19 演示台）、`Dockerfile`、`docker-compose.yml`、`start.bat` / `start.sh`、
`.dockerignore`、`docs/assets/trace_retry.svg`、`PLAN.md` 关卡 15~19。
