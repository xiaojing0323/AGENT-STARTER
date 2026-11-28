# 项目 02 启动骨架：带副作用的数据分析 Agent

一个**刻意留白**的项目脚手架。代码里的 `TODO(关卡 N)` 就是你要亲手实现的实践内容，
对应 `PLAN.md` 的关卡清单。请把它当成「施工图纸」，不要当成成品直接写进简历——
面试官问的正是这些留白处你怎么决策、踩了什么坑。

## 场景选择

用户用自然语言问一个关于 `sales` 表的问题，Agent 自主决定调用哪些工具完成：
只读查询走 `query_sql`，查看结构走 `describe_table`，写文件走 `save_chart`（需人工审批）。

选这个场景而不是「多 Agent 研究报告」的原因：

- **完全本地可跑**：不需要外部业务系统、不需要爬虫、mock 模式不需要 API key
- **有真实副作用**：能自然演示幂等、越权、审批、步数上限，只读助手演示不了这些
- **评测集好构造**：标准答案明确，任务成功率可自动判定
- **天然命中面试亮点**：金额/比率一律走 SQL 计算，模型不心算，即「确定性边界」
- **能自然接 MCP 与后续 RAG**：以后把 RAG 作为第 4 个工具挂进来，两个项目形成体系

## 快速开始

> 第一次写 Agent：先读同目录的 `START_HERE.md`（2~3 天、5 个「改一行」实验），
> 把主循环看懂再回来跑下面的命令。执行顺序见 `PLAN.md` 第负一节。

```bash
cd agent-starter
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env

python demo.py                       # 零 API key 跑通全链路
pytest -q                            # 护栏单元测试
python evals/run_eval.py             # 轨迹评测基线（当前分数很低是正常的）
python bench.py --n 20 --impl loop  # 成本 / 延迟基线，产出 bench_results.json
uvicorn agent.main:app --reload      # 起服务，POST /ask {"question":"按区域汇总销售额"}
```

`demo.py` 跑完会生成 `traces.jsonl`，那就是你的第一条 Agent 轨迹证据。
接真实模型：把 `.env` 里 `LLM_MODE` 改成 `api` 并填 `LLM_API_KEY`，
默认走 DeepSeek 兼容端点，换 Qwen / GLM 只需改 `LLM_BASE_URL` 与 `LLM_MODEL`。

两种 Agent 实现用 `AGENT_IMPL` 切换：

| 值 | 实现 | 用途 |
| --- | --- | --- |
| `loop` | 手写 Python 循环 | 先理解状态、失败恢复、护栏的本质 |
| `graph` | LangGraph StateGraph | 显式条件边、可持久化、可插审批断点 |

## 目录结构

```
agent-starter/
├── START_HERE.md            基础薄弱版起步：代码导览 + 5 个改一行实验
├── demo.py                  零依赖起步脚本
├── bench.py                 成本 / 延迟基准，产出 bench_results.json
├── DEPLOYMENT.md            部署与成本评估报告模板（中小厂必交）
├── agent/
│   ├── config.py            预算与开关（确定性边界集中处）
│   ├── tool_args.py         工具入参 Pydantic 模型：生成 schema + 应用层严格校验
│   ├── llm.py               模型适配层 + mock 回放
│   ├── tools.py             工具 schema、执行器、SQL 白名单、幂等
│   ├── sandbox.py           工具沙箱：路径白名单 + 独立子进程（关卡 6）
│   ├── guardrails.py        参数校验、注入检测、步数/token 预算
│   ├── trace.py             JSONL + Langfuse 双后端 span（关卡 4）
│   ├── checkpoint.py        checkpointer：断点落盘、原子认领、状态机（关卡 7）
│   ├── hitl.py              审批编排：暂停 / 断点恢复 / 只重放一次（关卡 7）
│   ├── loop.py              手写 Agent 循环
│   ├── graph.py             LangGraph 状态图
│   └── main.py              FastAPI：/ask /approve /pending /runs /feedback /traces
├── evals/
│   ├── golden_set.jsonl     10 条轨迹评测用例
│   └── run_eval.py          任务成功率 / 工具准确率 / 审批正确率
├── tests/
│   ├── test_guardrails.py   护栏回归测试
│   ├── test_sandbox.py      工具沙箱测试：路径白名单 / 审批副作用 / 子进程隔离
│   └── test_approval.py     关卡 7：审批恢复 / 幂等 / 抢占 / graph 恢复 / HTTP 回归
├── mcp_server.py            把工具集暴露为 MCP Server
├── requirements.txt
├── .env.example
└── Dockerfile
```

## 架构

```
用户问题
   ↓ 注入检测（应用层，非 prompt）
Agent 循环 / LangGraph 状态图
   ↓ 模型只产出 tool_call
护栏层：Schema 校验 · 步数 · token 预算 · 幂等键 · 写操作白名单
   ↓ 不可逆动作在此暂停
人工审批断点（HITL）
   ↓
工具执行：query_sql（SELECT 白名单）· describe_table · save_chart
   ↓ 每一步写 trace span
结果回灌为 observation → 继续循环 / 生成答案
```

## 关卡 3 · mock 多轨迹（已实现）

`agent/llm.py` 的 `MockLLM` 从固定回复改成可配置回放脚本：按 messages 里已有的
tool observation 数量推进，按用户问题关键词路由，或在 `MOCK_TRAJECTORY` 中强制指定：
`region`、`retry`（工具报错 → 重试 → 成功）、`write`（写操作审批）、`schema`、`filter`、
`ratio`、`abstain`、`path_traversal`、`idempotency`、`step_exhaustion`。
也可以用 `MockLLM(script=MockTrajectory(...))` 注入自定义脚本。

```bash
python evals/run_eval.py                     # mock 模式跑完 10 条用例
pytest -q tests/test_mock_llm.py             # 重试 / 审批 / 步数耗尽回归
$env:MOCK_TRAJECTORY="step_exhaustion"; $env:MAX_STEPS="3"; python demo.py "一直查询"
```

实测：10/10 任务成功、工具选择 1.0、审批正确率 1.0、注入拦截 1.0、平均 1.9 步；
全套测试 37 passed。基线测试假设 `ENABLE_RUN_PYTHON=false`，若本地 `.env` 打开了该开关，
两条沙箱默认配置用例需要先关掉再跑。

面试要点：失败不直接抛异常，而是转成 observation 回灌让模型自纠；
mock 全绿只证明链路与护栏正确，不代表真实模型的工具选择能力。

## 关卡 4 · trace 接 Langfuse（已实现）

`agent/trace.py` 保留原来的 span 形状 `{"ts_ms", "run_id", "span", **fields}`：
JSONL 永远写本地，Langfuse 作为**旁路**可选开。观测失败不会打断主链路。
新增字段都在 `**fields` 里：`latency_ms`（llm 为单次调用耗时、final 为端到端耗时）、
`cost_usd` / `input_cost_usd` / `output_cost_usd` / `cost_priced`（单价来自配置，默认未定价）、
`feedback` span 的 `rating` / `comment`（Langfuse 里转成 `user_feedback` score）。

```bash
# .env：开启前先 pip install langfuse（requirements.txt 已列）
LANGFUSE_ENABLED=true
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://cloud.langfuse.com
LLM_INPUT_PRICE_PER_MILLION=2      # 按厂商当前报价填，不内置
LLM_OUTPUT_PRICE_PER_MILLION=8

python demo.py "按区域汇总销售额"          # 一次请求即可覆盖四类 span
uvicorn agent.main:app --reload
curl -X POST localhost:8000/feedback -H 'Content-Type: application/json' \
  -d '{"run_id":"<上一步返回值>","rating":1,"comment":"准确"}'
```

Langfuse 里同一个 trace 下应看到 `guardrail`、`llm`（generation，带 usage/成本）、
`tool`、`final` 四类 span；打分显示为 `user_feedback` score。
v2 SDK 直接用 `run_id` 做 trace id；v3+（含 5.x）底层是 OpenTelemetry，trace id 必须是 32 位十六进制，
因此把 12 位的 `run_id` 左补零映射成 `Trace.langfuse_trace_id`（非十六进制 id 用 md5），
反馈 score 也挂到这个 id 上。
`trace.py` 按 SDK 能力自动选 v2 的 `trace()/score()` 或 v3+ 的 `start_observation()/create_score()`，
两种都能用，不需要改业务代码。
本地契约验证不需要真实账号：`pytest -q tests/test_trace.py`（FakeLangfuse 覆盖 v2 与 5.x 两套接口）。

面试要点：传统 APM 只认固定调用栈与 HTTP/DB 语义，看不懂「同一问题多轮模型调用 +
tool_call 回灌 + 不确定 token 成本」；LLM trace 以**一次用户请求 = 一个 trace**，
**每次模型调用 / 工具执行 / 护栏判定 / 最终答案 = 一个 span**，粒度定在「能独立归因成本与失败」处。

## 关卡 6 · 工具沙箱（已实现）

写操作默认不产生真实副作用：`save_chart` / `run_python` 都先返回 `NEEDS_APPROVAL`，审批通过后才执行。

| 防护 | 实现 | 验证 |
| --- | --- | --- |
| 路径白名单 | 仅允许写入 `artifacts/charts`（`CHART_OUTPUT_DIR` 可改），相对路径、`.json` / `.svg` 后缀；`resolve()` 后二次校验，拒绝 `..`、绝对路径、盘符与符号链接逃逸 | `pytest -q tests/test_sandbox.py` |
| 输出转义 | SVG 的标题与标签走 `html.escape`，模型输出不会被当成可执行标记 | 同上 |
| 代码隔离 | `run_python` 默认关闭（`ENABLE_RUN_PYTHON=true` 才暴露给模型），仍须审批；`sys.executable -I -c` 独立子进程、最小环境变量（不带 `LLM_API_KEY`）、超时不超过 `PYTHON_TIMEOUT_S`（默认 2s） | 同上 |
| 资源限制 | POSIX 下 `RLIMIT_CPU` / `RLIMIT_AS` / `RLIMIT_FSIZE`；Windows 只有新进程组 + 超时 | 平台差异见下文 |

```bash
pytest -q tests/test_sandbox.py   # 路径穿越 / 审批副作用 / 子进程隔离
```

**边界要如实讲**：这是教学级沙箱，不是生产隔离。Windows 没有 `RLIMIT`，强隔离要靠容器 / Job Object；
`preexec_fn` 在多线程服务里也不推荐直接使用。生产还需要 seccomp、独立低权限账号、审计日志与配额。

## 关卡 7 · 真正的人工审批（已实现）

`/approve` 已从占位实现换成「暂停 → 落盘 → 断点恢复」。核心是 `agent/checkpoint.py`
（断点持久化 + 状态机 + 原子认领）与 `agent/hitl.py`（编排层），
`loop` 与 `graph` 两种实现共用；`demo.py` / `evals` / `bench.py` 不传 checkpointer，
保持原有教学行为不变。

### 三步演示

```bash
# 固定 mock 写轨迹，避免真实模型的工具选择干扰演示；Windows PowerShell 用 $env: 前缀
$env:LLM_MODE="mock"; $env:MOCK_TRAJECTORY="write"; $env:LANGFUSE_ENABLED="false"
uvicorn agent.main:app --port 8000

# ① 写操作命中审批，进程在此暂停
curl -X POST localhost:8000/ask -H 'Content-Type: application/json' \
  -d '{"question":"把区域汇总结果保存成图表文件"}'
# → status=WAITING_APPROVAL，返回 run_id / pending_tool / checkpoint_path
curl localhost:8000/pending                          # 审批台
curl localhost:8000/runs/<run_id>                    # WAITING_APPROVAL

# ② 人工确认（被拒绝则传 approved=false）
curl -X POST localhost:8000/approve -H 'Content-Type: application/json' \
  -d '{"run_id":"<上一步 run_id>","approved":true}'
# → status=COMPLETED，run_id 不变，文件此时才落盘
curl localhost:8000/runs/<run_id>                    # COMPLETED
```

Windows PowerShell 里把 `curl` 换成 `curl.exe`。全套 HTTP 回归见
`pytest -q tests/test_approval.py`（10 条用例，不需要 API key）。

### 断点里存什么

| 字段 | 作用 |
| --- | --- |
| `run_id` / `trace_path` / `trace_elapsed_ms` | 审批前后是**同一次请求**，恢复后的 span 接在原时间轴上 |
| `messages` | 完整对话；暂停时 assistant 已声明 tool_calls，待审批那次还没有 `role=tool` 响应 |
| `pending_call` / `remaining_calls` | 被审批的调用（含 `call.id`，复用为幂等键）与同轮后续调用 |
| `tool_events` / `counters` | 轨迹证据、步数 / token / llm 调用次数，恢复后预算继续计数 |
| `impl` / `question` | 决定恢复时派给 `loop` 还是 `graph` 的续跑函数 |
| `status` / `executed_result` / `idempotency_key` | 状态机与两阶段提交凭证 |

状态机：

```text
WAITING_APPROVAL ──approved=false──> REJECTED（终态）
       │
       └──approved=true──> RESUMING ──> COMPLETED / FAILED（终态）
                               └──崩溃 + 租约到期 + force=true──> 回到 WAITING_APPROVAL
```

`claim()` 用进程内 `RLock` + 跨进程 `O_EXCL` 锁文件把「读状态 → 判定 → 改状态」包成一个事务：
两个审批人同时点通过，只有一个能进入 `RESUMING`，另一个拿 409。
`RESUMING` 是两阶段提交的第一阶段 —— 工具结果先写回 `executed_result` 再继续往下跑，
因此崩溃后 `force=true` 抢占恢复会直接复用首次结果，不会把不可逆操作再执行一遍。
`APPROVAL_LEASE_SECONDS`（默认 300）决定多久算「恢复被中断」。

### 为什么不是「重跑一遍整个任务」

暂停时把「缺一条 tool 响应的 messages + 未执行的调用」原样存下来。恢复时：

1. 只带 `approved=True` 与原 `idempotency_key`（即 `call.id`）**重放被审批的那一次调用**；
2. 把结果补成 `role=tool` 消息，接着执行同轮剩余的只读调用（若又遇到写操作则再暂停一次）；
3. 从这条 messages 继续驱动循环生成答案，历史 LLM 决策与已成功的工具一律不重放。

单工具写轨迹的验收证据（全部有自动化断言）：

- 审批前后 `run_id` 一致，`/runs/{run_id}` 从 `WAITING_APPROVAL` 推进到 `COMPLETED`；
- 同一 `run_id` 的 trace 只有 2 个 `llm` span（暂停前决策 1 次 + 恢复后答案 1 次）
  和 1 个 `tool` span（只有被审批的调用真正执行），`approval_resume` 记下幂等键；
- 同一 `idempotency_key` 再次执行返回 `cached=True`；
- 重复 / 并发审批返回 409，拒绝后无副作用且终态不可再审批；
- 新建 `CheckpointStore` + 空幂等缓存模拟进程重启，`force=true` 抢占后
  `replay_source=checkpoint`，既没有新的 `tool` span，也没有二次落盘。

`impl=graph` 同样支持：`call_tools` 命中写操作时抛 `ApprovalRequired`，外层把 LangGraph 的
`State` 快照翻成同构 checkpoint；恢复后从补齐 tool 响应的 messages 继续 `graph.invoke`。
关卡 9 再换 LangGraph 内置 checkpointer + `interrupt_before` 做取舍对比。

### 边界（面试要如实讲）

- `ToolExecutor._seen` 是进程内字典；断点文件解决了跨进程的「结果复用」，但生产仍要
  Redis / DB 幂等表 + 共享 checkpoint 存储（当前单机 JSON 文件不是分布式存储）。
- 审批没有身份、鉴权、理由与审计日志，生产要补审批人、双人复核和操作留痕。
- **审批通过不等于放行**：`save_chart` 路径白名单、`run_python` 子进程隔离仍在执行时生效，
  被拦时以 `status=ERROR` 回灌，不会让 `/approve` 变 500。

面试要点：不可逆动作的人工确认、暂停/恢复/抢占中断、状态持久化。
「审批后不能重跑整个任务」由 checkpointer + 幂等键 + `tool_call_id` 配对三者共同保证，
缺任何一个都会出现重复副作用，或模型看不到工具结果而反复调用。

## 关卡索引

**第一次接触 Agent、或 Python 后端 / 模型 API 还不熟：先读 `START_HERE.md`，不要直接开始刷关卡。**
它会带你把 60 行主循环看懂，用 5 个「改一行」实验建立调试直觉；
然后从 `PLAN.md` **第负一节**的四阶段表开始。

完整的 18 个关卡（目标 / 动手内容 / 验收标准 / 对应面试点）见 `PLAN.md` 第二 ~ 五节，
**那是按编号查阅的说明书，不是执行顺序**。执行顺序以 `PLAN.md` 第负一节（基础薄弱）或第零节（标准节奏）为准。
代码里用 `TODO(关卡 N)` 标注了落点，用 `grep -rn "关卡" agent/` 可以全部找出来。

下表为最早的通用口径，仅作索引，已被第零节 W1~W4 重排覆盖：

| 周 | 关卡 | 主线 |
| --- | --- | --- |
| 第 1 周 | 1~5 | 跑通链路、接真实模型、mock 多轨迹、trace 接 Langfuse、Pydantic 严格校验 |
| 第 2 周 | 6~10 | 工具沙箱、真正 HITL 状态恢复、迁 LangGraph、checkpointer 审批、Plan-and-Execute 对比 |
| 第 3 周 | 11~15 | 轨迹评测扩到 30+ 条、MCP Server、CI 门禁、成本与 p95、README 与简历定稿 |

## 完成时的 README 必须包含

这部分才是能写进简历的东西。做成表格，数字全部自己实测：

| 指标 | 基线 | 优化后 | 口径 |
| --- | --- | --- | --- |
| 任务成功率 | 待测 | 待测 | 30+ 条 golden set，脚本化场景 |
| 工具选择准确率 | 待测 | 待测 | 期望工具序列命中率 |
| 审批正确率 | 待测 | 待测 | 写操作是否 100% 命中审批 |
| 注入拦截率 | 待测 | 待测 | 注入测试用例集 |
| 平均步数 | 待测 | 待测 | ReAct 对比 Plan-and-Execute |
| p95 延迟 / 单次成本 | 待测 | 待测 | trace 里取真实值 |

另外必须有：一张架构图、一条「工具报错 → 重试 → 成功」的完整 trace 截图、
一节「这个 Agent 拒绝做什么」、一节「失败复盘：指标一升一降时我怎么决策」、
一个可公网访问的 Demo 链接。

### 目标中小厂时的额外交付标准

中小厂面试常像跟甲方谈项目，光有指标不够，还要能证明「东西交得出去」：

- [ ] `DEPLOYMENT.md` 填完：一页结论、三种部署形态对照、实测性能表、成本与盈亏平衡、并发估算方法、量化验收标准
- [ ] `bench_results.json` 接真实模型重跑过，能说清单次成本、p95、token 三个数的口径
- [ ] 云 API 与本地量化模型的**质量 / 延迟 / 成本三方对照**（关卡 16）
- [ ] 一条命令启动 + 5 分钟现场演示脚本，且预演过断网与模型超时（关卡 17）
- [ ] 需求边界、验收标准、变更控制写清楚，两个 STAR 故事按「约束 → 交付 → 成本 → 验收」讲（关卡 18）
- [ ] 简历项目段把**约束条件写在最前面**，而不是只报指标

关卡优先级、W1~W4 重排和 6 道必背场景题见 `PLAN.md` 第零节。
大厂口径里的「Plan-and-Execute 深度对比」「分层记忆」在中小厂可以降为口述，别投错时间。

## 面试可讲点（做完关卡后逐条自测）

1. 为什么执行权必须在应用层，不能交给模型？（工具 schema、白名单、幂等）
2. 手写 loop 与 LangGraph 状态图的取舍，什么场景下你会换回去？
3. Plan-and-Execute 与 ReAct 在同一评测集上的任务成功率、平均步数差异
4. Agent 调用退款/写文件工具如何避免参数错误、重复执行、越权？
5. 检索内容与工具返回为什么是不可信数据？分层防御有哪几层？
6. 会话状态 / 短期记忆 / 长期记忆怎么分层，上下文预算怎么分配？
7. 怎么评测一个会调工具的 Agent？为什么不能只看最终答案？
8. 上线后 Agent 偶发卡住，普通日志看不出来，你补了哪些观测能力？
9. 成本翻倍、p95 变高时，从 trace 的哪一段开始定位？
10. 为什么选这个框架？换模型或换框架要改多少代码？

**中小厂加问（比上面 10 条更容易被问到）**

- 单次 0.4 元、9 秒，怎么做到 0.1 元、3 秒且任务成功率不掉？先改什么，怎么证明质量没退化？
- 客户要求数据不出内网，架构怎么改？最低什么硬件？100 并发撑得住吗？
- 2 个人加 1 个实习生，1 个月能不能上线？砍什么、风险在哪？
- 公有云 API 和私有化怎么选？什么情况下你会劝客户别用 AI？
- 需求老变、验收标准不清、知识库更新不及时，怎么控返工？

答题套路：先确认约束（预算 / 工期 / 硬件 / 合规 / 并发）→ 给渐进式方案（缓存 → 路由 → 小模型替换）→ 每步都说用哪套评测证明质量没退化。别一上来报框架名。

## 安全边界（务必如实说明）

`query_sql` 白名单、注入正则、`agent/sandbox.py` 的路径白名单与子进程隔离都是**教学级实现**，不是生产沙箱。
关卡 6 已把 `save_chart` stub 换成真实落盘 + 白名单校验，`run_python` 也只在隔离子进程执行；
关卡 7 把「不可逆动作人工确认」从占位实现换成了带 checkpointer 的断点恢复，
但幂等缓存与断点都还是单机实现，也没有审批人身份与审计日志。
生产仍需要容器 / 独立低权限账号、最小权限凭据、共享幂等表与完整审计。
面试时主动讲清这一层边界反而是加分项，不要把这个骨架描述成生产系统。

## 与原手册的关系

`大模型应用工程师_三个月项目实战手册.html` 给的是默认顺序（先 RAG）。
本目录采用「先 Agent」的顺序变体，新的 12 周排期见 `PLAN.md` 第一节，
覆盖手册第七章的排期表；手册其余章节（简历写法、面试题映射、避坑清单）继续有效。
**目标定为中小厂后，以 `PLAN.md` 第零节的权重表、关卡优先级与 W1~W4 重排为准**，
手册里的通用口径（尤其是把评测与架构深度排在最前）需要按第零节降权。
