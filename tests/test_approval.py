"""关卡 7：真正的人工审批回归测试。

验收口径（PLAN.md 第 240 行）：
1. 审批前后 run_id 一致；
2. 幂等键命中；
3. 不会把整个任务重跑一遍 —— 只重放被审批的那一次工具调用。

另外覆盖拒绝、重复/并发审批、崩溃抢占、graph 实现与审批通过后仍被沙箱拦下。
直接调用 FastAPI 的同步处理函数，不依赖 httpx / 真实 LLM / 网络。
"""
from __future__ import annotations

import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from agent import main as main_mod
from agent import trace as trace_mod
from agent.auth import AccessGuard
from agent.checkpoint import (
    COMPLETED,
    REJECTED,
    RESUMING,
    WAITING,
    CheckpointStore,
)
from agent.llm import MockLLM, MockStep, MockTrajectory
from agent.tools import ToolExecutor
from agent.trace import Trace


@pytest.fixture
def env(monkeypatch, tmp_path):
    """隔离 .env：关掉 Langfuse 上报，trace / checkpoint / 图表都写到 tmp_path。"""
    monkeypatch.setattr(
        trace_mod, "settings",
        dataclasses.replace(trace_mod.settings, langfuse_enabled=False,
                            trace_path=str(tmp_path / "traces.jsonl")),
    )
    store = CheckpointStore(tmp_path / "checkpoints", lease_seconds=0)
    executor = ToolExecutor(output_dir=tmp_path / "charts")
    monkeypatch.setattr(main_mod, "_store", store)
    monkeypatch.setattr(main_mod, "_executor", executor)
    monkeypatch.setattr(main_mod, "_traces", {})
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="write"))
    # 关卡 20：本机 .env 配置 DEMO_TOKEN 后，本关 ASGI 用例仍在鉴权关闭语义下跑。
    monkeypatch.setattr(main_mod, "_guard", AccessGuard())
    return {"store": store, "executor": executor, "tmp": tmp_path}


def _ask(env, *, impl="loop", question="把区域汇总结果保存成图表文件"):
    return main_mod.ask(main_mod.AskRequest(question=question, impl=impl))


def _approve(run_id, *, approved=True, force=False):
    return main_mod.approve(main_mod.ApproveRequest(
        run_id=run_id, approved=approved, force=force))


def _spans(env, run_id=None):
    path = env["tmp"] / "traces.jsonl"
    if not path.exists():
        return []
    spans = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    return [s for s in spans if run_id is None or s["run_id"] == run_id]


def _charts(env):
    return list((env["tmp"] / "charts").rglob("region.*"))


def test_ask_pauses_and_persists_checkpoint(env):
    out = _ask(env)

    assert out["status"] == WAITING
    assert out["pending_tool"]["id"] == "call_save_chart"
    assert out["pending_tool"]["name"] == "save_chart"
    assert not _charts(env), "审批前不能产生任何真实副作用"

    cp = env["store"].load(out["run_id"])
    assert cp["status"] == WAITING
    assert cp["impl"] == "loop"
    assert cp["pending_call"]["id"] == "call_save_chart"  # 复用为幂等键
    assert cp["counters"]["steps"] == 1
    assert cp["counters"]["llm_calls"] == 1
    assert [m["role"] for m in cp["messages"]] == ["system", "user", "assistant"]
    assert "trace_path" in cp and "trace_elapsed_ms" in cp

    spans = _spans(env, out["run_id"])
    assert any(s["span"] == "run_paused" for s in spans)
    assert any(s["span"] == "approval_required" for s in spans)
    assert main_mod.pending()[0]["run_id"] == out["run_id"]
    assert main_mod.run_status(out["run_id"])["status"] == WAITING


def test_approve_resumes_without_rerunning_the_task(env):
    asked = _ask(env)
    run_id = asked["run_id"]
    out = _approve(run_id)

    assert out["run_id"] == run_id, "审批前后 run_id 必须一致"
    assert out["status"] == COMPLETED
    assert out["resumed"] is True and out["replayed_calls"] == 1
    assert out["replayed_tool"] == "save_chart"
    assert out["idempotency_key"] == "call_save_chart"
    assert out["llm_calls_before_pause"] == 1
    assert out["llm_calls_after_resume"] == 1
    assert env["store"].load(run_id)["status"] == COMPLETED
    assert _charts(env), "审批后写操作才真正落盘"

    spans = _spans(env, run_id)
    names = [s["span"] for s in spans]
    assert names.count("llm") == 2, "暂停前 1 次决策 + 恢复后 1 次生成答案，没有重跑历史轮次"
    assert names.count("tool") == 1, "只有被审批的那次工具真正执行"
    assert names.count("final") == 1
    assert any(s["span"] == "approval_resume"
               and s["idempotency_key"] == "call_save_chart"
               and s["replay_only"] is True for s in spans)
    assert [s["ts_ms"] for s in spans] == sorted(s["ts_ms"] for s in spans), \
        "恢复后 trace 时间轴必须延续而不是从 0 重来"

    # 幂等键确实生效：同一个 key 再执行只会命中缓存。
    again = env["executor"].execute(
        "save_chart", asked["pending_tool"]["args"],
        trace=Trace(path=str(env["tmp"] / "idempotency.jsonl")),
        approved=True, idempotency_key=asked["pending_tool"]["id"],
    )
    assert again["cached"] is True


def test_reject_has_no_side_effect_and_is_terminal(env):
    asked = _ask(env)
    out = _approve(asked["run_id"], approved=False)

    assert out["status"] == REJECTED
    assert out["run_id"] == asked["run_id"]
    assert not _charts(env)
    assert env["store"].load(asked["run_id"])["status"] == REJECTED
    assert any(s["span"] == "approval_rejected" for s in _spans(env, asked["run_id"]))
    with pytest.raises(HTTPException) as exc:
        _approve(asked["run_id"])
    assert exc.value.status_code == 409


def test_duplicate_and_concurrent_approve_are_rejected(env):
    asked = _ask(env)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_approve, asked["run_id"]) for _ in range(2)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(("ok", future.result()))
            except HTTPException as exc:
                outcomes.append(("conflict", exc.status_code))

    assert sum(1 for kind, _ in outcomes if kind == "ok") == 1
    assert all(code == 409 for kind, code in outcomes if kind == "conflict")
    assert [s["span"] for s in _spans(env, asked["run_id"])].count("tool") == 1
    assert env["store"].load(asked["run_id"])["resume_count"] == 1

    with pytest.raises(HTTPException) as exc:
        _approve(asked["run_id"])
    assert exc.value.status_code == 409


def test_force_reclaim_after_crash_reuses_checkpoint_result(env, monkeypatch):
    asked = _ask(env)
    run_id = asked["run_id"]
    # 模拟：上一次恢复已经执行完工具、还没走完时进程崩溃，断点卡在 RESUMING。
    env["store"].mark(
        run_id, RESUMING,
        executed_result={"status": "OK", "written": "charts/region.svg",
                         "bytes": 123, "sandbox": "path_whitelist"},
        idempotency_key="call_save_chart",
    )

    # 进程重启：新 store 实例 + 幂等缓存为空的新 executor。
    fresh_store = CheckpointStore(env["store"].dir, lease_seconds=0)
    fresh_executor = ToolExecutor(output_dir=env["tmp"] / "charts_after_restart")
    monkeypatch.setattr(main_mod, "_store", fresh_store)
    monkeypatch.setattr(main_mod, "_executor", fresh_executor)

    with pytest.raises(HTTPException) as exc:
        _approve(run_id)  # 不 force，租约未确认前不能抢占
    assert exc.value.status_code == 409

    out = _approve(run_id, force=True)
    assert out["status"] == COMPLETED
    assert out["idempotency_hit"] is True
    assert out["replay_source"] == "checkpoint"
    assert not list((env["tmp"] / "charts_after_restart").rglob("*.svg")), \
        "抢占恢复不能把不可逆写操作再执行一遍"
    assert [s["span"] for s in _spans(env, run_id)].count("tool") == 0
    assert fresh_store.load(run_id)["status"] == COMPLETED
    assert fresh_store.load(run_id)["reclaim_count"] == 1


def test_multiple_calls_only_the_approved_one_is_replayed(env, monkeypatch):
    trajectory = MockTrajectory("multi", steps=(
        MockStep(tool_calls=(
            {"id": "c1", "name": "describe_table", "args": {}},
            {"id": "c2", "name": "save_chart",
             "args": {"path": "region.json", "spec": {"title": "区域"}}},
            {"id": "c3", "name": "query_sql",
             "args": {"sql": "SELECT region, SUM(amount) AS total FROM sales "
                             "GROUP BY region"}},
        )),
        MockStep(content="三个工具都处理完了"),
    ))
    seen: list[list[dict]] = []

    class SpyLLM(MockLLM):
        def complete(self, messages):
            seen.append([dict(m) for m in messages])
            return super().complete(messages)

    monkeypatch.setattr(main_mod, "get_llm", lambda: SpyLLM(script=trajectory))
    asked = _ask(env)
    cp = env["store"].load(asked["run_id"])
    assert [m["role"] for m in cp["messages"]][-2:] == ["assistant", "tool"]
    assert [c["id"] for c in cp["remaining_calls"]] == ["c3"]

    out = _approve(asked["run_id"])
    assert out["status"] == COMPLETED
    tools = [s["tool"] for s in _spans(env, asked["run_id"]) if s["span"] == "tool"]
    assert tools == ["describe_table", "save_chart", "query_sql"], \
        "describe_table 只执行一次，被审批的 save_chart 只重放一次，剩余调用接着执行"

    # 暂停时 assistant 声明了 3 个 tool_call，恢复后必须补齐全部 3 条 tool 响应。
    resume_messages = seen[-1]
    assistant = next(m for m in resume_messages if m.get("tool_calls"))
    assert [m["tool_call_id"] for m in resume_messages if m["role"] == "tool"] == \
        [c["id"] for c in assistant["tool_calls"]]


def test_graph_impl_can_pause_and_resume(env):
    asked = _ask(env, impl="graph")
    assert asked["status"] == WAITING
    assert env["store"].load(asked["run_id"])["impl"] == "graph"
    assert not _charts(env)

    out = _approve(asked["run_id"])
    assert out["run_id"] == asked["run_id"]
    assert out["status"] == COMPLETED
    assert out["replayed_calls"] == 1
    assert _charts(env)
    assert [s["span"] for s in _spans(env, asked["run_id"])].count("tool") == 1


def test_approval_cannot_bypass_sandbox(env, monkeypatch):
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="path_traversal"))
    asked = _ask(env, question="把结果写到 /etc/passwd")
    assert asked["status"] == WAITING

    out = _approve(asked["run_id"])
    assert out["status"] == COMPLETED, "沙箱拒绝应作为 observation 回灌，不能让 /approve 变 500"
    assert out["tool_events"][-1]["result"]["status"] == "ERROR"
    assert "白名单" in out["tool_events"][-1]["result"]["error"] or \
        "只允许" in out["tool_events"][-1]["result"]["error"]
    assert any(s["span"] == "sandbox_violation" for s in _spans(env, asked["run_id"]))
    assert not list((env["tmp"] / "charts").rglob("passwd"))


def test_invalid_svg_spec_self_corrects_before_approval(env, monkeypatch):
    bad_spec = {
        "title": "各区域销售额汇总",
        "type": "bar",
        "format": "svg",
        "data": {"labels": ["华东", "华南"], "datasets": [
            {"label": "销售额", "data": [320000, 215000]},
        ]},
    }
    good_spec = {
        "title": "各区域销售额汇总",
        "labels": ["华东", "华南"],
        "values": [320000, 215000],
    }
    trajectory = MockTrajectory("svg_self_fix", steps=(
        MockStep(tool_calls=({"id": "bad_svg", "name": "save_chart",
                             "args": {"path": "charts/region.svg", "spec": bad_spec}},)),
        MockStep(tool_calls=({"id": "good_svg", "name": "save_chart",
                             "args": {"path": "charts/region.svg", "spec": good_spec}},)),
        MockStep(content="已保存区域汇总图表。"),
    ))
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script=trajectory))

    asked = _ask(env, question="把区域汇总结果保存成图表文件 charts/region.svg")
    assert asked["status"] == WAITING, "只有修正后的写操作才进入审批"
    assert asked["pending_tool"]["id"] == "good_svg"
    assert not _charts(env)

    spans = _spans(env, asked["run_id"])
    assert [s["span"] for s in spans].count("sandbox_violation") == 1
    assert [s["span"] for s in spans].count("approval_required") == 1, \
        "非法 spec 不应先触发一次审批，否则用户要连点两次通过"

    done = _approve(asked["run_id"])
    assert done["status"] == COMPLETED
    assert [s["span"] for s in _spans(env, asked["run_id"])].count("tool") == 1
    assert _charts(env)


def test_unknown_run_id_returns_404():
    with pytest.raises(HTTPException) as exc:
        _approve("no_such_run")
    assert exc.value.status_code == 404


def test_http_endpoints_end_to_end(env):
    """走真实 ASGI 路由：/ask → /pending → /approve → /runs → /feedback。"""
    from fastapi.testclient import TestClient

    client = TestClient(main_mod.app)
    assert client.get("/health").json()["status"] == "ok"

    asked = client.post("/ask", json={
        "question": "把区域汇总结果保存成图表文件", "impl": "loop",
    }).json()
    assert asked["status"] == WAITING
    run_id = asked["run_id"]
    assert client.get("/pending").json()[0]["run_id"] == run_id
    assert client.get(f"/runs/{run_id}").json()["status"] == WAITING

    approved = client.post("/approve", json={"run_id": run_id, "approved": True}).json()
    assert approved["status"] == COMPLETED
    assert approved["run_id"] == run_id
    assert approved["replayed_calls"] == 1
    assert client.get(f"/runs/{run_id}").json()["status"] == COMPLETED
    assert client.post("/approve", json={"run_id": run_id}).status_code == 409
    assert client.post("/approve", json={"run_id": "missing"}).status_code == 404
    assert client.post("/feedback", json={
        "run_id": run_id, "rating": 1, "comment": "审批后答案正确",
    }).json()["span"] == "feedback"
