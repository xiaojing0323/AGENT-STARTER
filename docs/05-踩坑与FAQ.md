# 05 · 踩坑与 FAQ + 变更日志

> 只记「现象 → 原因 → 处理」三行，不写长篇复盘。
> 能讲成 STAR 故事的坑标 [STAR]（约束 → 交付 → 成本 → 验收）。

## 一、FAQ（开发时遇到就往上加）

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 改 prompt 输出完全不变 | MockLLM 按 messages 里 tool 结果条数回放，不读 prompt | 预期行为；见 `START_HERE.md` 实验 1 |
| 改 `.env` 没反应 | 缺 `python-dotenv`，`config.py` 静默跳过 | `pip install -r requirements.txt` 或直接用命令行环境变量 |
| 答案变成「已停止：超出最大步数 1」 | MAX_STEPS=1，一次完整问答需 2 轮 | 看 trace 的 ERROR span，别先改 prompt |
| 看不到 `loop.py` 结尾那句提示 | 最后一轮一定先被 Budget 拦下，两道闸门重复 | 让 Budget 检查与循环次数用不同的值（一个很好的第一次改动） |
| `DELETE FROM sales` 没删掉数据 | `validate_sql_readonly()` 在工具执行前拦下，错误回灌为 observation | 预期行为；失败不终止让模型自纠 |
| 模型反复调同一个工具 | `role=tool` 消息没 append 或 `tool_call_id` 不匹配 | 查 `loop.py` 第 90~101 行 |
| `pytest` 报红 | 基线假设 `ENABLE_RUN_PYTHON=false` | `python -m pytest -q -x` 只看第一条断言 |
| 审批通过后又执行了一遍 | 幂等键 / checkpoint / `tool_call_id` 三者缺一 | 查 `approval_resume` span 与 `replayed_calls=1` |
| `curl` 在 PowerShell 报参数错 | `curl` 是 PowerShell 别名 | 用 `curl.exe` |
| Docker 首次拉镜像超时 | `auth.docker.io` 网络波动（2026-11-28 实测遇到过） | 重试 `docker pull` |

## 二、⭐ 可用于面试的 STAR 故事（准备 2 个就够）

[STAR] 故事 1 · 审批恢复为什么不能重跑整个任务
- 约束：不可逆动作（写文件）在 mock 与真实模型下都不能重复落盘；单机文件存储。
- 交付：`checkpoint.py` 暂停时存「缺 tool 响应的 messages + 未执行调用」，
  `claim()` 用 RLock + `O_EXCL` 锁文件做原子认领，幂等键复用 `call.id`。
- 成本：多一层状态机与断点落盘；两阶段提交先把结果写进 `executed_result`。
- 验收：同一 `run_id` 从 WAITING_APPROVAL → COMPLETED，只有 2 个 llm span / 1 个 tool span，
  重复审批返回 409，`force=true` 抢占后无新 tool span。见 `pytest -q tests/test_approval.py`。

[STAR] 故事 2 · 50 轮长对话把输入峰值从 22255 压到 2672
- 约束：固定窗口 4096，输出预留 20%，护栏规则与 tool 消息结构永不裁剪。
- 交付：三层记忆 + 四块比例预算 + 头尾摆放；超限按「旧工具结果 → 旧轮次 → 摘要/偏好 → 尾部锚点」收紧。
- 成本：摘要是确定性抽取（不调 LLM），零成本可复现；代价是质量不如模型摘要。
- 验收：`evals/context_budget.json`，50 轮最大输入 2672 ≤ 3277，四块均未越界，tool 配对完整。

## 三、变更日志（追加，不覆盖）

```text
## 2026-12-01
- 建立 docs/ 六个骨架文件；数字台账以 eval_results.json / eval_parity.json /
  context_budget.json / bench_results.json 为准，均为 mock 基线。
```

## 四、止损记录

卡超过 2 小时的现象写到 `../BLOCKERS.md`（一句话即可），然后跳过往下走。
写在这里的格式：`日期 · 关卡 N · 现象 · 试过什么 · 跳过后的依赖`。
