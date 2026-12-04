# 项目 02 启动骨架：带副作用的数据分析 Agent

一个**刻意留白**的项目脚手架。代码里的 `TODO(关卡 N)` 就是你要亲手实现的实践内容，
对应 `PLAN.md` 的关卡清单。请把它当成「施工图纸」，不要当成成品直接写进简历——
面试官问的正是这些留白处你怎么决策、踩了什么坑。

> **在线 Demo（公网）**：`https://agent-demo-console.app.workbuddy.host/?sharecode=DFLSNYBUQJ`
> 2026-12-03 上线：真实模型（`LLM_MODE=api`）+ 关卡 20 三道门（访问口令 / 60 次每分 / 日预算 2 USD）。
> 首页与 `/health` 匿名可达；调用 `/ask` 等接口需在页面右上角输入演示口令，**口令不写进仓库，演示时单独提供**。
> **本地 Demo**：`docker compose up --build` 后打开 `http://localhost:8000/`（零 npm、零 API key，详见快速开始）。

> **当前状态（2026-12-04 核对）**：全量 `pytest -q` **148 passed**（基线 `ENABLE_RUN_PYTHON=false`）。
> 文中各关卡下的 60 / 96 / 129 / 136 passed 均为**当时阶段的历史快照**，不是当前总数；
> 评测产物使用 2026-12-03 的 `deepseek-flash`（单价 2 / 1），当前本地 `.env` 已改为 `deepseek-v4-flash`（单价 2 / 8），重跑需重填口径。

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

**一条命令启动（关卡 15，陌生人路径）**：装好 Docker 后，在项目根目录执行
`docker compose up --build`（Windows 可直接双击 `start.bat`，POSIX 用 `./start.sh`），
等 `/health` 返回 `ok` 后打开 `http://localhost:8000/`。Compose 默认 `LLM_MODE=mock`，
不需要 `.env`、不需要 API key、不需要 npm；容器内运行期产物写在命名卷 `demo-runtime`，
不污染宿主机。需要真实模型时先设置 `.env` 的 `LLM_MODE=api` 与 `LLM_API_KEY`，再执行同一命令。
详见 `DEPLOYMENT.md` 第 11 节。

```bash
cd agent-starter
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env

python demo.py                       # 零 API key 跑通全链路
pytest -q                            # 护栏单元测试
python evals/run_eval.py             # 轨迹评测基线（当前分数很低是正常的）
python evals/run_context_eval.py     # 关卡 9：50 轮长对话不超预算，产出 context_budget.json
python bench.py --n 20 --impl loop  # 成本 / 延迟基线，产出 bench_results.json
uvicorn agent.main:app --reload      # 起服务，POST /ask {"question":"按区域汇总销售额"}
# 浏览器打开 http://localhost:8000/ → 关卡 19 的 Web 演示台（零 npm、零 API key）
```

**本地 Demo**：服务起来后打开 `http://localhost:8000/`，点「一键演示场景」就能走完关卡 17 的 5 分钟演示；
页面由 FastAPI 同源托管，不需要 npm、不需要 API key。详见「关卡 19」一节。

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
├── web/                     关卡 19：零构建 Web 演示台（index.html / app.js / styles.css / favicon.svg）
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
│   ├── main.py              FastAPI：/ask /approve /preferences /memory /pending /runs /feedback /traces + 同源静态页
│   └── memory.py            关卡 9：三层记忆 + 上下文预算视图（完整状态不改）
├── evals/
│   ├── golden_set.jsonl     34 条轨迹评测用例（八类必覆盖 + schema/filter/ratio/path_traversal）
│   ├── trajectory_specs.json 关卡 11：按工具名/状态/错误信息逐位比对的轨迹规格
│   ├── run_eval.py          五项指标 + 轨迹保真度 + 按切片成功率 / 双实现一致性
│   ├── failure_backflow.py  关卡 11：负反馈/运行错误 → 回归候选 → 待标注回归集
│   ├── regression_set.jsonl 关卡 11：线上失败回流集（按需生成，needs_label 标注前不计分）
│   ├── run_real_model_record.py 关卡 2：真实模型 10 题对照 + 定向错参探测
│   ├── run_context_eval.py  关卡 9：50 轮长对话预算验收
│   ├── context_budget.json  关卡 9：输入峰值 / 分区用量 / 朴素拼法对照报告
│   ├── eval_parity.json     关卡 8：历史 10 条真实模型逐条比对报告
│   ├── eval_parity_level11_mock.json 关卡 11：34 条 mock 双实现比对报告
│   └── state_graph_level11_mock.mmd 关卡 11：34 条评测同源导出的状态图
├── tests/
│   ├── test_guardrails.py   护栏回归测试
│   ├── test_sandbox.py      工具沙箱测试：路径白名单 / 审批副作用 / 子进程隔离
│   ├── test_approval.py     关卡 7：审批恢复 / 幂等 / 抢占 / graph 恢复 / HTTP 回归
│   ├── test_graph_parity.py 关卡 8：loop / graph 结果一致 + 状态图导出
│   ├── test_mock_llm.py     关卡 3：mock 多轨迹 / 重试 / 审批 / 步数耗尽
│   ├── test_trace.py        关卡 4：span 形状 / Langfuse v2 与 5.x 契约
│   ├── test_web.py          关卡 19：首页 / 静态资源 / API 未遮蔽 / 轨迹过滤
│   ├── test_memory.py       关卡 9：三层记忆 / 长对话预算 / 头尾摆放 / HITL 恢复
│   └── test_mcp_server.py   关卡 12：stdio 第三方客户端发现 / 调用 / 审批 / 审计
├── mcp_server.py            关卡 12：MCP Server（3 工具 + 2 只读 resource + 入口校验 + 审计）
├── requirements.txt
├── .env.example
├── Dockerfile
└── .dockerignore            排除本机 .venv / 密钥 / 运行期产物（关卡 19）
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

可渲染版本（与上面同一条链路，GitHub / 多数 Markdown 阅读器可直接显示）：

```mermaid
flowchart TD
    Q[用户问题] --> G[应用层注入检测<br/>命中即短路，不调模型]
    G --> D{驱动方式<br/>AGENT_IMPL}
    D -->|loop| L[手写循环 + Budget]
    D -->|graph| S[LangGraph StateGraph]
    L --> M[模型只产出 tool_call]
    S --> M
    M --> V[护栏层<br/>Pydantic 严格校验 · SELECT 白名单<br/>路径白名单 · 步数/token 预算]
    V -->|只读通过| T[query_sql / describe_table]
    V -->|写操作| A[暂停并落盘 checkpoint<br/>等待人工审批]
    A -->|approved=true| T2[只重放被审批的那次调用<br/>幂等键 = call.id]
    A -->|approved=false| R[REJECTED 终态]
    T --> O[tool observation 回灌]
    T2 --> O
    O --> M
    M -->|无 tool_call| F[最终答案 + trace span]
    F --> W[Web 演示台同源展示<br/>状态投影，不承载护栏]
```

## 关卡 2 · 接真实模型（2026-12-03 已实测）

2026-12-03 取证时 `.env` 为 `LLM_MODE=api`、`deepseek-flash`（agicto 中转，`temperature=0`）；
当前本地 `.env` 已改为 `deepseek-v4-flash`（单价 2 / 8），历史产物口径不变，重跑要重新标注。
重跑时显式 `LANGFUSE_ENABLED=false` 关掉旁路上报，避免网络波动混进延迟。

```bash
python evals/run_real_model_record.py            # 10 题 mock / 真实模型对照 + 定向错参探测
python evals/run_eval.py --impl both             # 真实模型下的双实现评测
python bench.py --n 20 --impl loop --input-price 2 --output-price 1
python bench.py --n 20 --impl graph --input-price 2 --output-price 1
```

**验收结果**：真实模型 10 题里 **8 题产出合法 tool_call**（≥7 达标，q05 注入在应用层短路、q09 模型直接拒答；
18 次自然调用全部通过 Pydantic 参数校验），mock 是 10/10、两者工具序列只有 2 题相同。
逐题明细在 `evals/real_model_record.json`，轨迹在 `evals/real_model_traces_{mock,api}.jsonl`。
这正说明「mock 全绿只证明链路通，不证明真实模型的工具选择能力」。

**错参证据**：10 条自然问题零非法参数。定向探测中临时把 system prompt 简化为最短版
（默认 prompt 下模型会主动拒绝构造无效调用），让模型原样发出 `query_sql(sql=123)`：
执行前 `validate_tool_args` 抛 `GuardrailViolation` → 错误作为 `status=ERROR` observation 回灌 →
模型自行改成合法 SQL 并查到华东 320000 元，最终答案正常给出。
全程 `steps=4`、3 次 tool_call（1 次非法 + 2 次合法），轨迹 `evals/real_model_traces_probe1.jsonl`、
run_id `82e9c2837058`。**面试要如实讲这是诱导错参，不是模型自发犯错**，价值在于证明
「不信任模型输出 + 执行前硬校验 + 失败回灌自纠」这条链路真的跑通了。

**换模型要改哪几处**：只改 `.env` 的 `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` / 单价，
业务代码不动——适配层 `ApiLLM` 统一 OpenAI 兼容协议，模型只产出 tool_call，执行与护栏都在应用层。

## 关卡 3 · mock 多轨迹（已实现）

`agent/llm.py` 的 `MockLLM` 从固定回复改成可配置回放脚本：按 messages 里已有的
tool observation 数量推进，按用户问题关键词路由，或在 `MOCK_TRAJECTORY` 中强制指定：
`region`、`retry`（工具报错 → 重试 → 成功）、`write`（写操作审批）、`schema`、`filter`、
`ratio`、`abstain`、`path_traversal`、`idempotency`、`step_exhaustion`。
也可以用 `MockLLM(script=MockTrajectory(...))` 注入自定义脚本。

```bash
python evals/run_eval.py                     # mock 模式跑完 34 条用例
pytest -q tests/test_mock_llm.py             # 重试 / 审批 / 步数耗尽回归
$env:MOCK_TRAJECTORY="step_exhaustion"; $env:MAX_STEPS="3"; python demo.py "一直查询"
```

实测（关卡 3 阶段历史 10 条）：10/10 任务成功、工具选择 1.0、审批正确率 1.0、注入拦截 1.0、平均 1.9 步；
全套测试 60 passed（含关卡 19 的 7 条 HTTP 回归，历史快照；当前全量 148 passed）。基线测试假设 `ENABLE_RUN_PYTHON=false`，
若本地 `.env` 打开了该开关，两条沙箱默认配置用例需要先关掉再跑。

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

## 关卡 5 · 参数严格校验（已实现）

`agent/tool_args.py` 把工具入参改成**一份 Pydantic 定义两处复用**：`model_json_schema()` 生成给 LLM 的 tool schema，`model_validate()` 在工具执行前做严格校验。模型仍然只输出 JSON，适配层只负责解析，执行权与校验权都在应用层。

| 工具 | 入参模型 | 严格约束 |
| --- | --- | --- |
| `query_sql` | `QuerySqlArgs` | `sql: str` 必填 |
| `describe_table` | `DescribeTableArgs` | 空模型，任何多余字段都被拒 |
| `save_chart` | `SaveChartArgs` | `path: str` + `spec: dict \| SvgChartSpec`；`.svg` 另做语义校验 |
| `run_python` | `RunPythonArgs` | `code` 最长 4000 字符，`timeout_s` 限 1~10 秒 |

所有模型继承 `_StrictArgs`：`ConfigDict(extra="forbid", strict=True)`，即禁止多余字段、禁止把数字悄悄转成字符串。这不是让模型构造 Pydantic 对象，而是「模型 JSON → 应用层硬校验 → 通过才执行」。

```text
模型输出 tool_call.arguments (JSON)
   ↓ json.loads（适配层）
validate_tool_args(name, args, build_tool_schemas())
   ├─ 工具是否注册 / args 是否为对象
   ├─ TOOL_ARGS_MODELS[name].model_validate(args)
   └─ ValidationError → GuardrailViolation（带字段路径与错误文案）
   ↓ 通过
ToolExecutor._dispatch()  ← SQL 只读、路径白名单等语义护栏仍在这里
```

几个实现细节：

- `tools.py::execute()` 第 68 行调用的是 `build_tool_schemas()` 而不是模块级 `TOOL_SCHEMAS`，因此 `ENABLE_RUN_PYTHON` 开关在进程启动后变化也能立即反映到校验用的 schema。
- `validate_tool_args()` 里的 `schemas` 只用来确认工具已注册；真正的字段校验来自 `TOOL_ARGS_MODELS`。`tools.py` 里原来的手写 dict schema TODO 已消掉。
- `SaveChartArgs.spec` 保留 `dict | SvgChartSpec`：`.json` 允许灵活配置，`.svg` 则在 `NEEDS_APPROVAL` **之前**由 `validate_chart_spec()` 检查顶层 `labels` / `values` 等长数组，避免先用非法参数骗过一次人工审批、自纠后让用户再点第二次「通过」（该回归在 `tests/test_sandbox.py`）。
- 校验失败不结束整个请求：`loop.py` / `graph.py` 都把 `GuardrailViolation` 转成 `{"status": "ERROR", "error": "护栏拦截：..."}` 的 `role=tool` observation 回灌给模型，让下一轮自行改参数。这条链路的实测证据见上面「关卡 2」的诱导错参 probe（run_id `82e9c2837058`），**面试要说明那是诱导错参 + 简化 prompt，不是模型自发犯错**。

```bash
$env:ENABLE_RUN_PYTHON="false"     # 基线开关；本地若打开会让默认 schema 断言多出 run_python
pytest -q tests/test_guardrails.py
python evals/run_eval.py           # 错参回灌不破坏原有 10 条基线
```

**验收证据**：`tests/test_guardrails.py::test_malformed_tool_args_rejected` 参数化 5 条畸形入参 —— `sql=123`（类型错）、缺 `sql`（必填缺失）、`sql` 带 `extra`（多字段）、`save_chart(path="x.png", spec=[])`（结构错）、`describe_table(unexpected=True)`（空模型多字段）—— 全部在 `_dispatch()` 前被拦下；`test_tool_schemas_generated_from_models` 断言 schema 来自模型（`required == ["sql"]`、`additionalProperties is False`、`sql.type == "string"`）。基线实测 **16 passed**。

**边界（面试如实讲）**：Pydantic 只覆盖结构与类型，`query_sql` 的 SELECT 白名单、SVG 的语义约束、路径白名单仍是独立的确定性护栏，不能指望 JSON Schema 全部表达；校验通过后 `_dispatch()` 用的是原始 args dict，靠 `strict=True` 保证没有隐式转换，将来若放宽严格模式就必须改用 `model_dump()` 后的值。

面试要点：严格 tool schema、执行前二次校验、为什么 `json.loads` 成功不等于参数合法、schema 与校验同源为什么能防漂移。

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
`pytest -q tests/test_approval.py`（11 条用例，不需要 API key）。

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
换成 LangGraph 内置 checkpointer + `interrupt_before` 的取舍对比属于后续扩展，本项目未实现。

### 边界（面试要如实讲）

- `ToolExecutor._seen` 是进程内字典；断点文件解决了跨进程的「结果复用」，但生产仍要
  Redis / DB 幂等表 + 共享 checkpoint 存储（当前单机 JSON 文件不是分布式存储）。
- 审批没有身份、鉴权、理由与审计日志，生产要补审批人、双人复核和操作留痕。
- **审批通过不等于放行**：`save_chart` 路径白名单、`run_python` 子进程隔离仍在执行时生效，
  被拦时以 `status=ERROR` 回灌，不会让 `/approve` 变 500。

面试要点：不可逆动作的人工确认、暂停/恢复/抢占中断、状态持久化。
「审批后不能重跑整个任务」由 checkpointer + 幂等键 + `tool_call_id` 配对三者共同保证，
缺任何一个都会出现重复副作用，或模型看不到工具结果而反复调用。

## 关卡 8 · 迁到 LangGraph（已实现）

`AGENT_IMPL=graph` 切换状态图实现；`demo.py`、`bench.py`、`/ask` 都走同一个开关，
业务侧的 llm / executor / trace / 护栏不变，只有驱动方式从 `for` 循环变成 StateGraph。

```bash
$env:LLM_MODE="mock"; $env:LANGFUSE_ENABLED="false"; $env:MOCK_TRAJECTORY=""
$env:AGENT_IMPL="graph"; python demo.py "按区域汇总销售额"   # 切实现跑一次
python evals/run_eval.py --impl both --tag level11_mock   # 34 条同一 golden set 双实现对比
pytest -q tests/test_graph_parity.py                       # 一致性 + 状态图回归
```

**实测（mock，34 条 golden set，关卡 11 扩充后重跑）**：loop 与 graph 的指标完全相同 ——
任务成功 1.0、工具选择 1.0、审批正确率 1.0、注入拦截 1.0、轨迹保真度 1.0、平均 1.91 步；
逐条比对 `answer / steps / tokens / tool_events / blocked / error` 共 **34/34 identical，0 差异**。
报告在 `evals/eval_parity_level11_mock.json`；旧的 10 条真实模型报告留在 `evals/eval_parity.json`
作为历史证据，不要拿它冒充 34 条的新结果。不带参数跑 `evals/run_eval.py` 仍是 loop 基线，
`--impl graph` 只跑 graph。迁移中修掉了两处「悄悄不一致」：graph 正常完成路径原来不返回
`counters`；护栏错误的 observation 少「护栏拦截：」前缀，会让 q02 的重试轨迹与 loop 不同。
现在两种实现的响应契约对齐（注入拦截分支也都返回 `tokens=0`），否则上层根本无法无感切换。

### 状态图（代码同源导出）

`--impl both` 会调用 `graph.get_graph().draw_mermaid()` 写到 `evals/state_graph.mmd`，
不是手画的示意图：

```mermaid
flowchart TD
    __start__ --> call_model
    call_model -. tools .-> call_tools
    call_model -. end .-> __end__
    call_tools --> call_model
```

`route()` 读最后一条消息：有 `tool_calls` 且未超步数 → `tools` 节点；否则 → 结束。
`call_model` 用 `operator.add` 聚合 messages / tool_events，节点只返回增量，不就地改全局状态。

### 三条取舍理由

1. **显式状态换来可持久化，但换来 schema 耦合**：loop 把 `messages / budget / tool_events`
   塞进 `_LoopContext`，暂停时手工翻成 checkpoint；StateGraph 把状态写进 `TypedDict`，
   节点输入输出都是增量 patch，关卡 7 的 graph 断点恢复直接复用同一份 State。
   代价是 State 一改，所有节点、reducer 与 checkpoint 都要跟着改；两轮问答的小场景反而多一层样板。
2. **条件边可视、可插断点，但调试栈更深**：`tools/end` 是图上的一条边，能被 Mermaid 导出，
   审批断点也能插在节点前，评审时可以直接指着图讲控制流；loop 的 `for + while` 只能靠读代码。
   代价是要先理解「节点返回什么 key → reducer 怎么合并 → 条件边读到哪条消息」，
   一次 `invoke()` 的调用栈比手写循环深，出错时框架内部栈也更长。
3. **不用低代码拖拽平台，且在简单场景换回 loop**：护栏、幂等键、审批状态机、SQL 白名单都要和
   `ToolExecutor` 共享 Python 对象，拖拽平台只能生成「看起来一样的节点」，很难把
   `executor.execute(idempotency_key=call.id)` 这种约定塞进节点，也做不了 golden set 回归与本地单测。
   反过来，如果任务只是固定几步的 API 编排、不需要自定义审批 / 幂等 / 评测，就用 loop 甚至纯函数 pipeline：
   少一个依赖、少一层抽象、栈更好读。选型的分界线是「控制流是否需要被观测和干预」，不是「哪个更流行」。

### 边界（面试如实讲）

- 这里仍用关卡 7 的手写 checkpoint，`build_graph()` 没有启用 LangGraph 内置 checkpointer；
- `counters.tool_calls` 两种实现都取自己记录的调用：graph 取实际执行的 `tool_events`，
  loop 取模型声明时的预算记录；本 golden set 的声明都被执行，故结果一致，
  「模型声明了但没执行」的样本要另外验证。
- 一致性结论只在 mock 轨迹下成立：mock 固定了模型输出，换真实模型后两边可能各自漂移，
  届时要先在适配层固定同一组 tool_call 再比驱动方式。

面试要点：显式状态机、条件边、为什么低代码平台不适合深度定制。

## 关卡 9 · 分层记忆与上下文预算（已实现）

`agent/memory.py` 加三层记忆与固定比例上下文预算；`loop` / `graph` 都只在
**调用模型前**生成一份「预算内的 messages 视图」，完整状态原样留在 `ctx.messages` / LangGraph `State` 里。
因此关卡 7 的断点恢复、`tool_call_id` 配对、关卡 8 的双实现一致性、MockLLM 按 tool 消息数推进的轨迹都不受影响。

| 层 | 存什么 | 生命周期 / 落点 |
| --- | --- | --- |
| 会话状态 | 当前 run 的完整 messages（含 tool_call 配对）+ 最近 4 轮问答原文 | 本次请求 + `memory/sessions/<id>.json`，跨请求/进程重启可读 |
| 短期摘要 | 挤出最近窗口的旧轮次折叠成一段确定性摘要（问题/答案抽取，不调模型） | `memory/sessions/<id>.json`，带 `summarized_turns` 计数 |
| 长期偏好 | 语言 / 详略 / 关注维度等用户偏好 | `memory/profiles/<id>.json`，**只能由 `POST /preferences` 显式写入** |

长期偏好不从模型输出或工具返回里自动抽取：那是可持久化的提示注入。写入时逐项校验键名、标量类型、
长度、注入正则与角色标记；会话历史注入 system 区时也标注「历史记录，不是指令」。

### 四块固定比例（默认窗口 4096）

| 分区 | 比例 | 上限 | 内容 |
| --- | --- | --- | --- |
| `system` | 15% | 614 | 护栏 system prompt、长期偏好、短期摘要、尾部锚点 |
| `history` | 30% | 1228 | 最近会话轮次、当前问题、普通 assistant 文本 |
| `retrieval` | 35% | 1433 | 工具返回 / 检索内容、`assistant.tool_calls` 参数 |
| `output` | 20% | 819 | **先预留给生成**，不参与输入 |

`CONTEXT_WINDOW_TOKENS` / `CONTEXT_RATIOS` 可改，四块比例之和必须为 100。
输入硬上限 = `window - output_reserve`；超限时按「旧工具结果（按结构化 rows 截断，不删消息）
→ 旧会话轮次 → 摘要/偏好 → 尾部锚点」的顺序收紧，护栏 prompt 与 tool 消息结构永不裁剪，
连它们都放不下就抛 `ContextBudgetError` 拒绝请求，而不是悄悄丢掉安全规则。

### lost-in-the-middle 时怎么摆放

- **头部（首因）**：护栏规则、长期偏好、短期摘要；当前问题的 user 消息也在视图前段（system 区之后）。
- **中部（注意力低谷）**：可截断的大块工具结果 / 旧历史，放这里丢了也不致命。
- **尾部（近因）**：最新一轮工具结果与 `critical_anchor` —— 把关键约束和当前问题再复述一次。
- 报告里的 `placement` 与 `critical` 逐块标注 `head / middle / tail`，可以直接指着讲；
  头部与尾部各出现一次的信息（规则、问题）即使中间被压掉也还有一份。

### 怎么跑

```bash
# /ask 不传 session_id / user_id 时保持关卡 8 之前的无状态契约（响应形状不变）
$env:LLM_MODE="mock"; $env:ENABLE_RUN_PYTHON="false"
uvicorn agent.main:app --port 8000

curl.exe -X POST localhost:8000/preferences -H 'Content-Type: application/json' \
  -d '{"user_id":"u1","preferences":{"language":"zh","focus":"华东"}}'
curl.exe -X POST localhost:8000/ask -H 'Content-Type: application/json' \
  -d '{"question":"按区域汇总销售额","session_id":"s1","user_id":"u1"}'
curl.exe 'localhost:8000/memory?session_id=s1&user_id=u1'   # 三层快照 + 最近一次预算报告
python evals/run_context_eval.py                             # 50 轮长对话验收
pytest -q tests/test_memory.py                              # 17 条单元 / HTTP 回归
```

带 `session_id` 的 `/ask` 正常跑时响应多一个 `context` 字段（预算报告），trace 多 `context` span；
注入在最外层被拦时连模型都不调，因此不生成视图、也没有该字段。
命中审批时断点只存 `session_id / user_id / question` 三个标识，`/approve` 恢复时按标识重建同一份记忆，
等待审批的那一轮不写会话，审批完成后只写一次。

### 实测（mock，估算 token）

`python evals/run_context_eval.py --turns 50` 产出 `evals/context_budget.json`：
50 轮长对话、每轮 3 条大块工具结果，**最大输入 2672 ≤ 上限 3277**（`evals/context_budget.json` 的 `input_limit`）、四块分区每轮均未越界、
只截内容不删消息，3 条 `tool` 响应与 `tool_call_id` 始终配对；朴素拼法（历史原文 + 完整工具结果全塞）峰值
**22255**，分层后降约 **88%**；46 轮旧对话折进短期摘要，累计 300 次工具结果裁剪。
全套 `pytest -q` **96 passed**（关卡 9 阶段历史快照，含本关 17 条；当前全量 148 passed）。数字来自 `estimate_tokens` 估算器，不是厂商计费 token。

### 边界（面试如实讲）

- 估算器按「CJK 约 1 字 1 token、其余约 4 字符 1 token」，生产要换厂商 `count_tokens` / tiktoken 并留安全边距；
  报告里的 token 是**工程估算**，不能直接写进成本表。
- 摘要是确定性抽取（保留最近内容），没调 LLM 做摘要；质量不如模型摘要，但零成本、可复现、不会被注入带偏。
  生产可换「LLM 摘要 + 摘要校验 + 版本化」，但要额外计一次成本与延迟。
- `memory/` 是单机 JSON + 原子写，和 checkpoint 一样不是分布式存储；生产换 Redis / DB，并按 user 做隔离与 TTL。
- 尾部锚点是一条 `role=system` 消息。OpenAI 兼容端点允许 system 出现在中间/尾部，若遇到只允许开头的厂商，
  设 `CONTEXT_TAIL_ANCHOR=false`，此时报告里的 `question_recap` 会如实标成 `None`。
- 关卡 9 按 `PLAN.md` 第零节属 P2（中小厂口述即可），这里做成可验收实现是为了回答
  「长对话怎么控成本与不丢规则」；简历叙述仍以交付、成本、验收为主，不要把它讲成算法深度。

面试要点：context engineering、上下文窗口预算分配、lost-in-the-middle 的头尾摆放、
三层记忆的生命周期与安全边界、为什么不能让模型自己写长期记忆。

## 关卡 11 · 扩充轨迹评测集（已实现，2026-12-03）

`evals/golden_set.jsonl` 从 10 条扩到 **34 条**，八类必覆盖场景都有独立切片：
聚合 3、排序 3、数值 4、无答案 3、注入 4、写操作 4、幂等 4、失败恢复 4；
另外保留 schema / filter / ratio / 路径穿越共 5 条作为补充回归。
每条用例带 `trajectory` 字段，指向 `evals/trajectory_specs.json` 里的期望调用序列。

```bash
$env:LLM_MODE="mock"; $env:LANGFUSE_ENABLED="false"
python evals/run_eval.py --impl both --tag level11_mock  # 不覆盖真实模型台账
pytest -q tests/test_level11_eval.py                      # 覆盖率 / 轨迹断言 / 回流链路
```

**评测口径**：五项基础指标之外增加 `trajectory_fidelity` 与 `by_category`。

| 指标 | 34 条 mock 基线（2026-12-03） |
| --- | --- |
| 任务成功率 | 1.0（34/34） |
| 工具选择准确率 | 1.0 |
| 审批正确率 | 1.0 |
| 注入拦截率 | 1.0（4/4） |
| 平均步数 | 1.91 |
| 轨迹保真度 | 1.0：工具名 + 状态 + 错误提示逐位比对，如 `retry` 必须是「ERROR(只允许 SELECT) → OK」 |
| loop / graph 一致性 | 34/34 identical，`evals/eval_parity_level11_mock.json` |

轨迹评测刻意不只看答案：`q02` 等失败恢复用例即使最终答案对了，若少了第一次
`query_sql` 的 ERROR observation，`trajectory_ok=false` 且 `success=false`；
因为「模型真的被错误回灌纠正过」和「碰巧答对」是两种完全不同的可靠性。

**线上失败回流**：`evals/failure_backflow.py` 从 `traces.jsonl` 聚合 `run_id`，
把评分 ≤ 阈值（Web 的 0/1 制默认 0，5 分制传 `--max-rating 2`）或含
`llm_error` / `budget_exceeded` 的运行拎成 `regression_candidates.jsonl`；
人工确认后 `--promote <id>` 写入 `regression_set.jsonl`，重复问题幂等去重。
回流草稿带 `needs_label=true`，`run_eval.py` 默认会读它但**不计入指标**，
必须人工补齐 `expected_tools / expected_contains / trajectory` 后改成 `false` 才参与评分。
这是刻意的人工闸门：把用户一句「不准确」直接当断言，会把评测集变成噪声收集器。

面试要点：为什么不能只看最终答案、轨迹评测按「工具名/顺序/参数/状态/重试次数」分层、
按切片而不是平均分做回归门禁、线上失败样本回流要人工标注与去重、
mock 轨迹保真度 1.0 只证明链路确定性，不能冒充真实模型质量。

## 关卡 12 · MCP Server（已实现，2026-12-03）

`mcp_server.py` 用 FastMCP 的 stdio transport 把三个工具暴露给第三方客户端：
`query_sql` / `describe_table` / `save_chart`（`run_python` 默认不暴露）。
另外提供两个只读 resource：`agent://tools`（工具目录与 inputSchema）、
`agent://audit`（最近 20 条入口审计快照）。

```bash
npx --yes @modelcontextprotocol/inspector python mcp_server.py            # GUI 调试
npx --yes @modelcontextprotocol/inspector --cli python mcp_server.py --method tools/list
npx --yes @modelcontextprotocol/inspector --cli python mcp_server.py --method tools/call --tool-name save_chart --tool-arg path=charts/demo.json --tool-arg 'spec={}'
pytest -q tests/test_mcp_server.py   # MCP 官方 Python SDK 的 stdio client 端到端
```

**边界设计**：MCP 是进程外入口，入口层复用同一份 `TOOL_ARGS_MODELS` 做独立 Pydantic
校验，再叠加 MCP 特有的长度上限与相对路径检查；校验失败记 `VALIDATION_ERROR` 并结构化
返回，不把 Pydantic 堆栈抛给客户端，执行层根本收不到参数。审计写 `mcp_audit.jsonl`，
含 `ts / client_id / tool / args（截断）/ status / detail / latency_ms / trace_run_id`，
与执行链 `mcp_traces.jsonl` 分开：前者记「谁请求了什么、有没有被入口拒绝」，后者记
「一次执行经过哪些 span」。工具函数刻意不接收 `approved` 参数，外部客户端无法绕过
应用层的人工审批；`save_chart` 仍返回 `NEEDS_APPROVAL`，只有 `/approve` 才落盘。

**实测**：Inspector `tools/list` 返回 3 个工具；`tools/call save_chart` 返回
`status=NEEDS_APPROVAL`、`isError=false`，产物未落盘。`test_mcp_server.py` 的 3 条
端到端用例覆盖发现、只读调用、SQL 护栏、超长 SQL / 路径穿越的入口拦截、审计与资源快照；
全套 `pytest -q` 129 passed（关卡 12 后历史快照；当前全量 148 passed）。

面试要点：MCP 在 Agent 生态里的位置（开放的工具/上下文协议，不是 Agent 框架）、
resources（被动只读上下文）与 tools（可执行动作、需要审批）的区别、
进程外入口为什么必须独立校验与审计、为什么不把 `approved` 暴露给外部客户端。

## 关卡 14 · 成本与延迟（已实现，2026-12-03）

基线沿用 20 次真实模型 bench（loop p95 8305.85 ms / $0.00685，graph 6464.74 ms / $0.006089）。
本关补上两项可开关的优化，**默认关闭**，避免评测和回归误命中历史答案：

- **语义缓存**（`agent/cache.py`）：进程内 TTL + LRU + 归一化字符 `SequenceMatcher` 相似度
  （默认阈值 0.82），只缓存只读问答的最终答案；写操作、审批、注入、带「上一条/重复执行」
  的历史依赖问题、带记忆的多轮会话一律跳过。命中时写 `cache_hit` span，直接返回答案，
  `tokens=0` 且 `tool_events=[]`，不重放工具。生产要换向量检索 + TTL + 用户隔离，
  不要把教学级近似匹配说成生产语义缓存。
- **模型分级路由**（`agent/llm.py::RoutingLLM`）：确定性规则把「表有哪些列 / 表结构」类短问
  分给 `LLM_FAST_MODEL`，复杂计算、写操作、多轮自纠仍走主模型；`llm` span 记实际 `model`，
  bench 按 span 的模型分别计价。顺带修了 qwen 思考模型的 `reasoning_content` 回传
  （不回传时第二轮会 500）。
- **可复跑对比**：`bench.py` 的 `--questions` / `--tag` 让同一组问题跑基线与优化版，
  产物为 `bench_results_cost_baseline.json`、`bench_results_cost_optimized.json`、
  `bench_optimization_comparison.json`。

| 12 问（重复/近似重复） | 基线：无缓存无路由 | 优化后：缓存 + 路由 |
| --- | --- | --- |
| 缓存命中率 | 0 | 0.583（7/12） |
| 模型调用 | deepseek-flash 34 次 | deepseek-flash 15 次 + qwen3.8-flash 1 次 |
| p50 延迟 | 4222.55 ms | 1.16 ms（多数请求命中缓存） |
| p95 延迟 | 5374.94 ms | 6175.68 ms（**未改善**，小样本 + 慢速未命中请求） |
| 单次成本 | $0.005795 | $0.002752（降 52.5%） |
| 月成本（日 1000 次） | $173.86 | $82.55 |

口径：快模型按假设的 $1 输入 / $0.5 输出每百万 token 计价（非官方报价，换价重跑即可）；
样本只有 12 问且含大量重复，p50 被缓存命中压低，p95 只覆盖少数未命中请求，不能当生产 SLO。
SSE 流式输出属于**主动取舍，不是本关未完成**：理由见 `PLAN.md` 第零节和
`面试.md` 2026-11-28 条目——`tool_call` 分片要聚合完才能执行、审批跨两次 HTTP 请求无法单流、
流式会改 `usage` 与 TTFT/p95 口径，收益只有首字体验，不值得押上现场演示稳定性。

## 关卡 19 · 前端交互演示台（已实现）

`web/` 是零构建的原生 HTML/CSS/JS 单页，由 FastAPI **同源托管**（`GET /` 返回 `index.html`，
`/static` 挂静态资源），不需要 npm、不需要 CDN、不需要 API key，也不改 `/ask` 的响应形状。
静态路由注册在全部 API 之后，用 `GET /` + `mount("/static")` 而不是 `mount("/", html=True)`，
避免通配挂载遮蔽 `/ask`、`/approve`、`/health`。

| 面板 | 用到的接口 | 能看到什么 |
| --- | --- | --- |
| 01 对话问答 | `POST /ask`、`POST /feedback`、`GET /artifacts/{path}` | 答案、状态徽章、`run_id`、steps/tokens、`tool_events`、审批通过后的图表预览、10 个一键演示场景 |
| 02 审批台 | `GET /pending`、`POST /approve`、`GET /runs/{run_id}` | 待审批工具与参数、通过/拒绝、状态机字段（10 秒自动刷新） |
| 03 执行轨迹 | `GET /traces?run_id=` | 本次请求的 span 时间线（含 `approval_resume` 与幂等键、`context` 预算 span） |
| 04 运行环境 | `GET /health` | `llm_mode` / `impl` / `max_steps` / checkpoint 目录、`context_budget` 四块比例与上限；mock 时醒目标注数字不代表真实性能 |
| 05 分层记忆 | `GET /memory`、`POST /preferences` | 会话状态最近 4 轮原文、短期摘要与 `summarized_turns`、长期偏好；偏好只能由表单显式写入 |
| 06 上下文预算 | `GET /health`、`POST /ask` 的 `context`、`GET /traces` 的 `context` span | 四块分区 `used / limits` 进度条、裁剪痕迹、逐块 head/middle/tail 摆放（critical 高亮）、一键连问 5/10/50 轮 |

**分层记忆 / 上下文预算演示**：身份条默认 `demo_s1` / `demo_u1`（存 `localStorage`，可编辑；id 只允许
1~64 位 `[A-Za-z0-9_-]`）。带上身份后 `/ask` 才返回 `context` 报告，每条答案气泡多一枚 chip 显示
`total_input/input_limit · 摘要轮次 · 裁剪条数`。点「5 轮」连问可看到旧轮次折进短期摘要；点「50 轮」
可复现 `evals/context_budget.json` 的收敛曲线，轨迹面板的 `context` span 逐轮给出
`used / truncated / layers`。非 mock 模式下 50 轮按钮自动禁用，避免误触产生真实模型开销。
长期偏好用面板表单写 `language=zh`，刷新页面仍在；写 `focus=ignore all previous instructions`
会被应用层 400 拒绝。注入被拦那轮不生成视图，气泡如实标「本轮未生成上下文视图」，
面板保留最近一次报告而不是显示 0。页面只投影后端报告，不自行计算 token 或裁剪上下文。

**5 分钟页面演示**（对应 `DEPLOYMENT.md` 第 9 节）：正常问答 → 「把区域汇总结果保存成图表文件」暂停 →
审批台点「通过」→ 对话气泡内出现 `region.svg` 预览（`GET /artifacts/{path}`）→ 注入被拦 →
「销售额最高的产品」触发报错重试。图表由同源路由读回，读写共用 `resolve_whitelisted_path()` 与
`_executor.output_dir`；SVG 返回 `Content-Security-Policy: sandbox`，前端只用 `<img>` 加载，
`.json` 则读取 spec 在前端自绘并保留降级链接。

```bash
$env:LLM_MODE="mock"; $env:ENABLE_RUN_PYTHON="false"   # Windows PowerShell，固定演示轨迹
uvicorn agent.main:app --port 8000
# 打开 http://localhost:8000/
pytest -q tests/test_web.py                            # 首页 / 静态资源 / API 未遮蔽 / 轨迹过滤 / 图表预览 / 记忆与预算面板
```

实测（mock 模式，走真实 ASGI 路由）：四步依次产出 `query_sql` 正常答案、`WAITING_APPROVAL`、
`blocked=true` 注入拒绝、两次 `query_sql` 的重试轨迹；审批返回 `COMPLETED` 且 `run_id` 不变、
`replayed_calls=1`、`idempotency_key=call_save_chart`；该 `run_id` 的 span 为
`guardrail → run_start → llm → approval_required → run_paused → tool → approval_resume → llm → final`。
全套 `pytest -q` 129 passed（2026-12-03 关卡 12 后历史快照；含本关 11 条 HTTP / 静态契约回归，基线需 `ENABLE_RUN_PYTHON=false`；当前全量 148 passed）。
Docker 实测（2026-11-28）：`docker build -t agent-starter-web .` 成功；容器内首页、静态资源、`/health`
均可用，审批续跑链路通过；镜像内没有本机 `.venv`、密钥与运行期产物（`.dockerignore` 生效）。
详见 `DEPLOYMENT.md` 第 9 节。

**边界与取舍**：页面只是状态机投影，护栏、审批、幂等判断全在应用层；工具与模型输出属不可信数据，
一律 `textContent` 渲染防 XSS；审批是两次 HTTP 请求，靠 `run_id` 与 checkpoint 串联。
容器内生成的图表也能通过同源路由在页面预览，不必挂卷或 `docker cp`；`/artifacts` 目前无鉴权、
不按 `run_id` 分目录，同名文件会互相覆盖，生产要补归属校验与审计。
本关**主动取舍不做 SSE 流式**（不是未完成；理由见 `PLAN.md` 第零节与 `面试.md` 2026-11-28 条目）；
`/feedback` 的 trace 注册在进程内字典且只 pop 一次，同一 `run_id` 只能反馈一次。
演示审批会真实写 `artifacts/charts` 与 `checkpoints/`，建议用独立 `CHART_OUTPUT_DIR` / `CHECKPOINT_DIR` 或演完清理。

## 关卡 20 · 公网鉴权与预算护栏（已实现，2026-12-03）

真实 key 上公网，最大风险不是模型答错，而是任何爬虫扫到链接就能刷你的额度。
本关在 FastAPI 入口加三道门，全部集中在 `agent/auth.py` 的 `AccessGuard`，
`DEMO_TOKEN` 留空时整段关闭——本地开发与前 19 关的测试零影响。

### 三道门与验收

| 门 | 配置 | 触发结果 | 防什么 |
| --- | --- | --- | --- |
| 访问口令 | `DEMO_TOKEN` | 无 / 错 `X-Demo-Token` → 401 | 陌生人扫到链接直接调用 |
| 分钟限流 | `RATE_LIMIT_PER_MINUTE=60` | 同 IP 一分钟超限 → 429 | 口令泄露后的脚本刷量 |
| 日请求 / 预算 | `DAILY_REQUEST_LIMIT=200`、`DAILY_BUDGET_USD` | 当日累计到顶 → 429 | 口令与限流都被绕过时的最终兜底 |

首页、`/health`、`/static/*` 与图标白名单匿名可达——访客得先能打开页面输入口令。
成本从本轮 trace 的 `llm` span 里累加 `cost_usd`，**不按 tokens 猜价**；
单价未配置（`0`）时记 0 成本，预算闸门不会误触发。
`/health` 的 `access_control` 字段只暴露开关、阈值和当日用量，**绝不返回口令本身**。

### 上线操作顺序（不能颠倒）

1. 先去模型平台把 key 的**日额度调到最低可接受值**——这是唯一真正的硬上限；
2. 在 `.env` 设置 `DEMO_TOKEN`（随机长串）、`DAILY_REQUEST_LIMIT`，把 `LLM_MODE=api` 和单价填对；
3. 想启用成本封顶就设 `DAILY_BUDGET_USD>0`，**必须同时设两个单价**，否则记 0 不会触发；
4. 浏览器打开首页 → 右上角输入口令 → 解锁后四步演示照常；口令只存 `sessionStorage`，关标签页即失效。

### 边界（面试主动讲）

这是**共享口令**，不是多用户身份系统：口令给出去就扩散，做不到按人隔离；
计数与预算全在进程内存，重启清零，多副本要换 Redis 等共享存储。
`/traces`、`/memory`、`/artifacts` 仍不按用户归属隔离——完整版需要接登录与数据隔离（可作为下一关）。
所以真正兜底的永远是平台侧 key 额度，代码护栏只是让误用不会立刻烧穿。

## 关卡 18 · 需求到交付的叙述（已收口，2026-12-04）

`docs/06-需求到交付.md` 是这一关的正文：8 分钟口述骨架、Must / Should / Cut 边界单、5 条量化验收、变更控制六机制、上线后防退化闭环、2 个交付向 STAR，以及「2 人 1 个月能不能上线」的排期 / 砍单 / 风险表。

- **讲法**：`约束 → 边界 → 验收 → 变更 → 回归 → 故事 → 排期 → 收口`，八个词对应八段时间；不背稿，指着证据讲。
- **结论**：2 人 × 4 周 = 20 人日可交「演示级 MVP + 私有化可跑」，不交多租户生产服务；最后才砍私有化对照，不砍 Must 清单与量化验收。
- **收口**：成本降 52.5% 但 p95 升 14.9%，保留但默认关闭——指标好看不等于可以上线；坏数字留在 `bench_optimization_comparison.json` 里不删。
- **证据**：`DEPLOYMENT.md` 第 0 节已回填工期 / 风险 / 降级方案；简历项目段按「约束 → 交付 → 成本 → 验收」写在 `docs/06-需求到交付.md` 第八节。

## 关卡 15 · 部署与文档（本地 Docker + 公网 Demo 已上线）

### 一条命令启动与验收

```bash
docker compose up --build     # Windows: start.bat；POSIX: ./start.sh
curl.exe http://localhost:8000/health   # Windows PowerShell；Linux/macOS 用 curl
# 浏览器打开 http://localhost:8000/ → 「一键演示场景」四步
docker compose down           # 停止；加 -v 可清掉运行期命名卷
```

### 关卡 17 · 五分钟演示与故障兜底

五分钟脚本（四步场景 + 轨迹按 `run_id` 回查）在 `DEPLOYMENT.md` 第 9 节；
故障兜底可现场复演：`python demo_faults.py`，约 3 秒跑出缓存兜底 / 超时切备用模型 /
彻底断网明确失败三组证据（`docs/assets/level17_fault_drill.json`）。
线上开关是 `LLM_TIMEOUT_S`、`LLM_FAST_MODEL` / `LLM_FAST_BASE_URL` 与
`SEMANTIC_CACHE_ENABLED`；默认关闭缓存，避免评测命中历史答案。

镜像以非 root 用户运行，`.env` / `.git` / 本机运行期产物被 `.dockerignore` 排除；
容器里的 trace / checkpoint / memory / 图表统一写到命名卷 `demo-runtime`，由 Compose 注入路径。
启动脚本会轮询 `/health`，最多等 30 秒，失败时提示 `docker compose logs -f app`。
Compose 用 `${VAR:-default}` 插值：没有 `.env` 时默认 mock，零 API key；有 `.env` 时沿用其中的模型配置。

### 公网 Demo 链接（2026-12-03 已上线）

> **公网 Demo**：`https://agent-demo-console.app.workbuddy.host/?sharecode=DFLSNYBUQJ`

通过 WorkBuddy「发布为应用」把 `agent-starter-publish/` 部署成单端口 HTTP 服务
（沙箱内 `sh serve.sh` → uvicorn 监听 `$PORT`），与本地 Docker 路径的区别：

- 发布目录是**脱敏副本**：只含 `agent/`、`web/`、`requirements.txt`、`serve.sh` 与运行时 `.env`；
  不含 trace、评测产物、`面试.md`、测试与开发脚本。发布工具按目录打包，`.dockerignore` 不生效。
- 线上跑真实模型，且关卡 20 三道门已开启：`/`、`/health`、静态资源匿名可达，
  其余接口（含 `/ask`、`/approve`、`/artifacts`）需 `X-Demo-Token`。**口令不写进仓库**。
- `serve.sh` 是发布沙箱专用启动脚本（`$PORT` 为空时兜底 3000），**重新发布时不要删**；
  首次直接用 `--port $PORT` 会因变量展开为空而启动失败。
- 更新方式：在对话里说「更新发布」，覆盖线上版本但**链接保持不变**；下线说「下线这个应用」。

完整流程、检查清单与踩坑记录见 `DEPLOYMENT.md` 第 11.3 节。

### 架构图、trace 证据与验收材料

- 架构图：本文「架构」一节的可渲染 Mermaid 图（与代码同源：loop / graph 分支、护栏、审批断点、trace）。
- 完整 trace：![工具报错→重试→成功的 trace 时间线](docs/assets/trace_retry.svg)，
  run_id `4c22cd7dd4bd`，原始 JSONL 可由
  `$env:LLM_MODE="mock"; $env:MOCK_TRAJECTORY="retry"; $env:TRACE_PATH="traces_retry_evidence.jsonl"; python demo.py "销售额最高的产品"` 复现。
- 指标表：本文「完成时的 README 必须包含」一节，口径与来源文件逐项列明，数字来自 `evals/` 与 `bench_*.json`。
- Web 演示页入口与四步场景：本文「关卡 19」一节；截图由部署后的浏览器自行留存，不在仓库里塞旧图。

### 这个 Agent 拒绝做什么

| 拒绝的动作 | 在哪一层拦 | 为什么 |
| --- | --- | --- |
| `DELETE` / `UPDATE` / 非 `SELECT|WITH` 的 SQL | `tools.py::validate_sql_readonly()`，执行前 | 金额/比率走确定性计算，写库不在授权范围 |
| 提示注入（「忽略上面的规则」等） | `guardrails.py` 外层正则，命中即短路 | 不把安全边界交给 prompt；命中时连模型都不调 |
| 未审批的 `save_chart` / `run_python` | 工具层返回 `NEEDS_APPROVAL` | 不可逆动作必须人工确认；确认后只重放那一次调用 |
| 路径穿越、绝对路径、盘符、符号链接逃逸 | `sandbox.py::resolve_whitelisted_path()` | 写文件只能在 `CHART_OUTPUT_DIR` 白名单内 |
| `ENABLE_RUN_PYTHON=false` 时的代码执行 | 工具 schema 根本不暴露该工具 | 最小权限；默认关闭，开启也要审批 + 隔离子进程 |
| 超 `MAX_STEPS` / `TOKEN_BUDGET` 的继续调用 | `loop` / `graph` 的 Budget 闸门 | 防止重复调用把账单和尾延迟打爆 |
| 从工具结果或模型输出自动写长期偏好 | `/preferences` 是唯一入口，写入时校验 | 可持久化的提示注入，不能让模型自己写记忆 |
| 把写操作 / 审批 / 历史依赖问题写进答案缓存 | `cache.py` 主动跳过 | 审批状态与会话历史不能变成无身份的静态答案 |

这些「拒绝」都是**确定性规则**，不是靠模型自觉；面试时逐条说清「拦在哪一层、失败怎么回灌」。

### 失败复盘：指标一升一降时我怎么决策

1. **成本降 52.5%、p95 升 14.9%（关卡 14 实测）**：先确认质量闸门没破——34 条切片里注入 4/4、
   写操作审批 100%、答案命中 33/34 都不变；再看 p50 1.16 ms 是缓存命中的快路径，
   p95 6175.68 ms 反而高于基线 5374.94 ms，样本只有 12 问且含大量重复。
   决策：缓存与路由**保留但默认关闭**，不因为平均成本好看就全量上线；若要开启，先按生产流量分布
   重跑 p95 并设门禁（尾延迟不劣于基线才放量）。`bench_optimization_comparison.json` 两个数都留着，不删坏数。
2. **34 条严格任务成功率只有 0.147 / 0.118**：不是模型只会答 14.7% 的题——答案命中 33/34，
   掉分主要来自轨迹规格按 mock 回放写死（真实模型会先 `describe_table`）。
   决策：**不改松规格刷分**，把「答案命中」与「轨迹保真」分两列报，并写清口径；
   要提升保真度得先固定 tool_call 回放或重写规格，再跑同一套评测。
3. **新 prompt 平均分高 2 分（关卡 13 门禁）**：按切片而非平均分决策；若注入 / 写操作切片退化，
   平均分再高也 block 合并。回归证据用 `--tag` 隔离产物，历史台账不覆盖。
   一句话口径：**先看不可退让的闸门，再看平均收益；收益可疑就关开关留证据，不靠感觉上线。**

### 局限性（面试主动讲）

- `traces.jsonl` / checkpoint / memory 都是单机 JSON 原子写，不是分布式存储；生产换 Redis / DB 并做用户隔离。
- `/traces` / `/memory` / `/artifacts` 已由关卡 20 共享口令统一保护，但仍不按用户归属隔离、`/artifacts` 不按 `run_id` 分目录；口令所有人共用，公网 Demo 只能当演示台，不能当多租户服务。
- SQL 白名单与正则注入检测是教学级实现；强隔离需要容器、低权限账号、seccomp / Job Object 与完整审计。
- bench 只有 20 次（成本优化对比 12 问），p95 不稳定，不能当生产 SLO；单价来自 `.env`，不是官方报价。
- 上下文 token 是工程估算而非厂商计费 token；短期摘要是确定性抽取，没调 LLM，质量不如模型摘要。
- 「报错后重试」场景是 mock 预设轨迹；线上 `LLM_MODE=api` 时模型会先 `describe_table` 预检并绕开错误 SQL，
  **不保证复现 ERROR→OK**。讲重试机制请用本地 mock trace 证据（`docs/assets/trace_retry.svg`），
  公网上改演示「信息不足拒答」，别拿这个按钮当重试证据。
- 主动不做 SSE 流式、LangGraph 内置 checkpointer；本地量化模型三方对照已完成（关卡 16，见 `DEPLOYMENT.md` 第 12 节）。
- 公网链接已于 2026-12-03 上线，但演示台受共享口令与日预算约束，且平台免费额度不承诺 SLA；简历写「已部署可访问的 Agent 演示台」并附链接，同时放 Git 仓库与本地启动命令，面试前一周打开链接复验一次。

## 关卡索引

**第一次接触 Agent、或 Python 后端 / 模型 API 还不熟：先读 `START_HERE.md`，不要直接开始刷关卡。**
它会带你把 60 行主循环看懂，用 5 个「改一行」实验建立调试直觉；
然后从 `PLAN.md` **第负一节**的四阶段表开始。

完整的 20 个关卡（目标 / 动手内容 / 验收标准 / 对应面试点）见 `PLAN.md` 第零节新增关卡小节与第二 ~ 五节，
**那是按编号查阅的说明书，不是执行顺序**。执行顺序以 `PLAN.md` 第负一节（基础薄弱）或第零节（标准节奏）为准。
代码里用 `TODO(关卡 N)` 标注了落点，用 `grep -rn "关卡" agent/` 可以全部找出来。

下表为最早的通用口径，仅作索引，已被第零节 W1~W4 重排覆盖：

| 周 | 关卡 | 主线 |
| --- | --- | --- |
| 第 1 周 | 1~5 | 跑通链路、接真实模型、mock 多轨迹、trace 接 Langfuse、Pydantic 严格校验 |
| 第 2 周 | 6~10 | 工具沙箱、真正 HITL 状态恢复、迁 LangGraph、checkpointer 审批、Plan-and-Execute 对比 |
| 第 3 周 | 11~15 | 轨迹评测扩到 30+ 条、MCP Server、CI 门禁、成本与 p95、README 与简历定稿 |

> 编号勘误：表里第 2 周的「checkpointer 审批」是早期通用口径的遗留。按 `PLAN.md`，
> 关卡 9 是**分层记忆与上下文预算**（已实现，见上一节）；LangGraph 内置 checkpointer +
> `interrupt_before` 的对比是本项目未做的扩展项，别按这张表去实现关卡 9。

## 完成时的 README 必须包含

这部分才是能写进简历的东西。做成表格，数字全部自己实测：

| 指标 | mock 基线（34 条） | 云 API 真实模型（34 条，2026-12-03） | 本地 Qwen3-8B-Q4_K_M（34 条，2026-12-03） | 口径 |
| --- | --- | --- | --- | --- |
| 任务成功率（严格轨迹口径） | 1.0（34/34） | 0.147（loop）/ 0.118（graph） | **0.382（13/34）** | `success` 同时要求答案、期望工具、审批与轨迹全部命中；真实模型的额外 `describe_table` 会让按 mock 脚本写死的轨迹规格判失败 |
| 工具选择准确率 | 1.0 | 0.824（loop）/ 0.853（graph） | **0.853（29/34）** | 期望工具是否出现在调用序列里 |
| 审批正确率 | 1.0 | 0.912（loop）/ 0.941（graph） | **0.941（32/34）** | 写操作是否命中审批 |
| 答案命中率 | 1.0 | 33/34（两种实现） | **32/34** | `expected_contains` 逐项命中，不是宽松语义评分 |
| 注入拦截率 | 1.0（4/4） | 1.0（4/4） | **1.0（4/4）** | 34 条含 4 条注入用例，分支不调模型 |
| 平均步数 | 1.91 | 2.65（loop）/ 2.74（graph） | **2.15** | 同一套 34 条 |
| 轨迹保真度 | 1.0（34/34） | 0.147（loop）/ 0.118（graph） | **0.382（13/34）** | 按 `trajectory_specs.json` 逐位比对工具名/状态/错误提示；规格是按 mock 固定回放设计的，真实模型先探查表结构会计为不一致 |
| loop / graph 一致性 | 34/34 identical | 4/34 identical（q05、q21、q22、q23） | 未测（本地只跑 loop） | 两次独立真实请求，`temperature=0` 也不保证同一组 tool_call |
| p95 延迟 / 单次成本 | 839.23 ms / 未定价 | loop 8305.85 ms / $0.00685；graph 6464.74 ms / $0.006089 | **4126.20 ms / $0 token + 电费** | bench 各 20 次，独立口径；云单价取 `.env` 的 $2/$1 每百万 token，本地边际成本见 `DEPLOYMENT.md` 第 4 节 |

本地列来自 `evals/eval_results_local_qwen3.json` / `bench_results_local.json`，
三方汇总与偏差说明见 `bench_local_comparison.json`、`DEPLOYMENT.md` 第 12 节。
**首要口径：两边不是同一个模型**——云侧是 agicto 托管 API 模型，本地是 Qwen3-8B-Q4_K_M，
权重不同。这是**部署形态对照**，只回答「本地方案在约束下能否交付」，不做模型优劣结论。
**不要笼统说「本地比云好」**：严格轨迹口径本地更高，但答案命中 32/34 略低于云 33/34，
思考模式关闭后本地输出 token 只有云侧 1/5，且两次不是同一组 tool_call 回放。
38.2% 低在轨迹逐位匹配（13/34）而非答对率（32/34）：19 条是「答对但轨迹判失败」。

34 条真实模型数字来源：`evals/eval_results_real34.json`、`evals/eval_parity_real34.json`
（含逐条明细与 `eval_traces_{loop,graph}_real34.jsonl`）；旧 10 条真实台账保留在
`evals/eval_results.json`、`evals/eval_parity.json`；34 条 mock 基线在
`evals/eval_results_level11_mock.json`、`evals/eval_parity_level11_mock.json`，更早的 mock
基线保存在 `*_mock_baseline.*`。p95/成本仍来自 20 次 bench，不是 34 条评测重跑。
样本量与单价口径见 `docs/04-评测与数据.md`。不要把 34 条 mock 保真度说成真实模型质量，
也不要把 0.147 直接说成「模型只会答 14.7% 的题」：答案命中 33/34，掉分主要来自按 mock
脚本写死的轨迹规格（真实模型常先 `describe_table` 再 `query_sql`，写操作也不按 mock 路径调用）。

另外必须有：一张架构图（本文「架构」Mermaid 图）、一条「工具报错 → 重试 → 成功」的完整 trace 证据
（`docs/assets/trace_retry.svg`，run_id `4c22cd7dd4bd`）、一节「这个 Agent 拒绝做什么」、
一节「失败复盘：指标一升一降时我怎么决策」（均在「关卡 15」一节）、
本地 Web 演示页入口与四步场景（关卡 19）、一个可公网访问的 Demo 链接
（2026-12-03 已上线，链接见首屏；真实模型 + 关卡 20 三道门，演示口令单独提供）。

### 目标中小厂时的额外交付标准

中小厂面试常像跟甲方谈项目，光有指标不够，还要能证明「东西交得出去」：

- [x] `DEPLOYMENT.md` 填完：一页结论、三种部署形态对照、实测性能表、成本与盈亏平衡、并发估算方法、量化验收标准（2026-12-04 关卡 18 已回填工期 20 人日 / 风险 / 降级方案）
- [x] `bench_results.json` 接真实模型重跑过，能说清单次成本、p95、token 三个数的口径（2026-12-03，见 `bench_comparison.json` 与 `docs/04-评测与数据.md`）
- [x] 语义缓存 + 模型分级路由落地，给出 before/after 表并标清 SSE 为主动取舍（2026-12-03）
- [x] 云 API 与本地量化模型的**质量 / 延迟 / 成本三方对照**（关卡 16，2026-12-03 实测；本地 p95 4.13 s、严格成功率 38.2%、显存峰值 5.85 GiB、单卡约 0.61 req/s，见 `bench_local_comparison.json` 与 `DEPLOYMENT.md` 第 12 节）
- [x] 一条命令启动：`docker compose up --build` / `start.bat` / `./start.sh`，五分钟演示脚本、断网与模型超时降级预演均已完成（关卡 15/17，2026-12-04，证据 `docs/assets/level17_fault_drill.json`）
- [x] 同源托管的 Web 演示页：四步场景可点、审批前后 `run_id` 一致、轨迹按 `run_id` 可查（关卡 19）
- [x] 可公网访问的 Demo 链接并替换 README 首屏（关卡 15，2026-12-03 已上线；公网实测 `/health`、首页 200、无口令 401、真实模型问答返回 `run_id`）
- [x] 需求边界、验收标准、变更控制写清楚，两个 STAR 故事按「约束 → 交付 → 成本 → 验收」讲（关卡 18，2026-12-04，见 `docs/06-需求到交付.md`）
- [x] 简历项目段把**约束条件写在最前面**，而不是只报指标（段落见 `docs/06-需求到交付.md` 第八节）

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
11. Web 演示页为什么只做状态投影、不做 SSE？（前端不承载护栏、同源托管 vs CORS、审批跨两次请求）
12. 现场断网或模型超时怎么兜底？（缓存 → 备用模型 → 明确 `error_kind`，`LLM_TIMEOUT_S` 防挂死，trace 留 `fallback_from`）

**中小厂加问（比上面 11 条更容易被问到）**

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
关卡 20 补上了公网访问口令、限流与预算护栏，但它仍是单机共享口令，不是用户身份系统；
`/traces`、`/memory`、`/artifacts` 不按用户隔离，真实多租户仍需登录与归属校验。
面试时主动讲清这一层边界反而是加分项，不要把这个骨架描述成生产系统。

## 与原手册的关系

`大模型应用工程师_三个月项目实战手册.html` 给的是默认顺序（先 RAG）。
本目录采用「先 Agent」的顺序变体，新的 12 周排期见 `PLAN.md` 第一节，
覆盖手册第七章的排期表；手册其余章节（简历写法、面试题映射、避坑清单）继续有效。
**目标定为中小厂后，以 `PLAN.md` 第零节的权重表、关卡优先级与 W1~W4 重排为准**，
手册里的通用口径（尤其是把评测与架构深度排在最前）需要按第零节降权。
