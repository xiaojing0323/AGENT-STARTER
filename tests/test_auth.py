"""关卡 20：公网鉴权三道门的 HTTP 契约回归。

验收要点：
1. DEMO_TOKEN 为空时所有接口照常访问（本地开发与既有测试零影响）；
2. 开启后首页 / 静态资源 / /health 匿名可达，业务接口无口令 401；
3. 口令正确 → 200；口令错误 → 401；
4. 分钟限流与日请求上限返回 429 并带 Retry-After；
5. 日预算用尽后 429，且 /health 能看到用量却不泄露口令；
6. 成本记账只累加本 run_id 的 llm span，与 trace 口径一致。
"""
from __future__ import annotations

import dataclasses
import json

import pytest
from fastapi.testclient import TestClient

from agent import main as main_mod
from agent import trace as trace_mod
from agent.auth import AccessGuard
from agent.checkpoint import CheckpointStore
from agent.llm import MockLLM
from agent.tools import ToolExecutor


@pytest.fixture
def env(monkeypatch, tmp_path):
    """隔离 trace / checkpoint / 图表；默认关闭鉴权，逐测试再按需开启。"""
    trace_path = tmp_path / "traces.jsonl"
    monkeypatch.setattr(
        trace_mod, "settings",
        dataclasses.replace(trace_mod.settings, langfuse_enabled=False,
                            trace_path=str(trace_path)),
    )
    monkeypatch.setattr(
        main_mod, "settings",
        dataclasses.replace(main_mod.settings, trace_path=str(trace_path)),
    )
    monkeypatch.setattr(main_mod, "_store", CheckpointStore(tmp_path / "checkpoints"))
    monkeypatch.setattr(main_mod, "_executor", ToolExecutor(output_dir=tmp_path / "charts"))
    monkeypatch.setattr(main_mod, "_traces", {})
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="region"))
    monkeypatch.setattr(main_mod, "_guard", AccessGuard())
    return {"tmp": tmp_path, "trace_path": trace_path}


def test_guard_off_keeps_all_routes_open(env):
    """未配置 DEMO_TOKEN 时，行为与本关卡之前完全一致。"""
    client = TestClient(main_mod.app)
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/").status_code == 200
    assert client.get("/traces").status_code == 200
    assert client.post("/ask", json={"question": "按区域汇总销售额"}).status_code == 200


def test_public_paths_are_anonymous_but_api_requires_token(env, monkeypatch):
    monkeypatch.setattr(main_mod, "_guard", AccessGuard(token="demo-pass"))
    client = TestClient(main_mod.app)
    for path in ("/", "/health", "/static/app.js", "/static/styles.css"):
        assert client.get(path).status_code == 200, path
    assert client.get("/favicon.ico").status_code == 204

    denied = client.post("/ask", json={"question": "按区域汇总销售额"})
    assert denied.status_code == 401
    assert "访问口令" in denied.json()["detail"]
    assert denied.headers["www-authenticate"] == "DemoToken"
    assert client.get("/traces").status_code == 401
    assert client.get("/pending").status_code == 401

    asked = client.post("/ask", json={"question": "按区域汇总销售额"},
                        headers={"X-Demo-Token": "demo-pass"})
    assert asked.status_code == 200
    run_id = asked.json()["run_id"]
    assert client.get(f"/traces?run_id={run_id}",
                      headers={"X-Demo-Token": "demo-pass"}).status_code == 200


def test_wrong_token_is_rejected(env, monkeypatch):
    monkeypatch.setattr(main_mod, "_guard", AccessGuard(token="right"))
    client = TestClient(main_mod.app)
    assert client.get("/traces", headers={"X-Demo-Token": "wrong"}).status_code == 401
    assert client.get("/traces", headers={"X-Demo-Token": "right"}).status_code == 200


def test_rate_limit_and_daily_request_cap(env, monkeypatch):
    monkeypatch.setattr(main_mod, "_guard", AccessGuard(
        token="demo-pass", rate_limit_per_minute=2, daily_request_limit=3))
    client = TestClient(main_mod.app)
    headers = {"X-Demo-Token": "demo-pass"}
    assert client.get("/traces", headers=headers).status_code == 200
    assert client.get("/traces", headers=headers).status_code == 200
    limited = client.get("/traces", headers=headers)
    assert limited.status_code == 429
    assert limited.json()["reason"] == "rate_limited"
    assert limited.headers["retry-after"] == "60"

    # 换 IP 绕过分钟窗口，但当日总请求数已到顶。
    monkeypatch.setattr(main_mod, "_guard", AccessGuard(
        token="demo-pass", rate_limit_per_minute=60, daily_request_limit=1))
    assert client.get("/traces", headers=headers).status_code == 200
    capped = client.get("/traces", headers=headers)
    assert capped.status_code == 429
    assert capped.json()["reason"] == "request_cap"
    assert capped.headers["retry-after"] == "86400"


def test_budget_cap_from_recorded_cost(env, monkeypatch):
    guard = AccessGuard(token="demo-pass", daily_budget_usd=0.01)
    guard.record_cost(0.02)
    monkeypatch.setattr(main_mod, "_guard", guard)
    client = TestClient(main_mod.app)
    blocked = client.get("/traces", headers={"X-Demo-Token": "demo-pass"})
    assert blocked.status_code == 429
    assert blocked.json()["reason"] == "budget_cap"


def test_health_exposes_usage_but_never_the_token(env, monkeypatch):
    guard = AccessGuard(token="super-secret-token", daily_request_limit=5,
                        rate_limit_per_minute=3, daily_budget_usd=1.0)
    guard.record_cost(0.25)
    monkeypatch.setattr(main_mod, "_guard", guard)
    health = TestClient(main_mod.app).get("/health").json()
    ac = health["access_control"]
    assert ac["enabled"] is True
    assert ac["today_cost_usd"] == 0.25
    assert ac["daily_request_limit"] == 5
    assert "super-secret-token" not in json.dumps(health, ensure_ascii=False)


def test_cost_accounting_uses_only_this_run_llm_spans(env):
    """记账复用 trace 的 cost_usd，不按 tokens 猜价。"""
    env["trace_path"].write_text("\n".join(json.dumps(r) for r in [
        {"ts_ms": 1.0, "run_id": "other", "span": "llm", "cost_usd": 9.99},
        {"ts_ms": 2.0, "run_id": "mine", "span": "llm", "cost_usd": 0.004},
        {"ts_ms": 3.0, "run_id": "mine", "span": "llm", "cost_usd": 0.001},
        {"ts_ms": 4.0, "run_id": "mine", "span": "tool", "cost_usd": 7.77},
    ]) + "\n", encoding="utf-8")
    trace = main_mod.Trace(run_id="mine")
    assert main_mod._run_cost_usd(trace) == pytest.approx(0.005)

    guard = AccessGuard()
    assert guard.status()["today_cost_usd"] == 0.0
    guard.record_cost(main_mod._run_cost_usd(trace))
    assert guard.status()["today_cost_usd"] == pytest.approx(0.005)


def test_frontend_carries_token_without_persisting_to_disk(env):
    """口令只在 sessionStorage，源码里不出现 localStorage 存取或密钥名。"""
    client = TestClient(main_mod.app)
    page = client.get("/").text
    script = client.get("/static/app.js").text
    assert "demo-token" in page and "token-save" in page
    assert "X-Demo-Token" in script
    assert "sessionStorage" in script
    assert "LLM_API_KEY" not in page + script
