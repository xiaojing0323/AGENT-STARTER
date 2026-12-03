"""关卡 19：Web 演示页的 HTTP 契约回归。

验收要点：
1. 首页与静态资源同源可访问；
2. 静态挂载没有遮蔽任何既有 API 路由（本关唯一可能伤到其他关卡的地方）；
3. `/traces?run_id=` 只返回该 run_id 的 span，不传时保持原有行为；
4. 页面不读取本地密钥，也没有引入 SSE 端点（本关明确不做流式）；
5. 分层记忆 / 上下文预算面板只消费既有接口，后端算法与响应形状不变。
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
from agent.memory import MemoryStore
from agent.tools import ToolExecutor


@pytest.fixture
def env(monkeypatch, tmp_path):
    """隔离 .env：trace / checkpoint / 图表都写到 tmp_path，不污染本机演示数据。"""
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
    monkeypatch.setattr(
        main_mod, "_store",
        CheckpointStore(tmp_path / "checkpoints", lease_seconds=0),
    )
    monkeypatch.setattr(main_mod, "_executor", ToolExecutor(output_dir=tmp_path / "charts"))
    monkeypatch.setattr(main_mod, "_traces", {})
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="region"))
    # 关卡 20：本机 .env 若配置了 DEMO_TOKEN（如准备发布时），本关的 HTTP 契约
    # 测试仍应在「鉴权关闭」语义下运行，否则 9 个用例会被 401 误伤。
    monkeypatch.setattr(main_mod, "_guard", AccessGuard())
    return {"tmp": tmp_path, "trace_path": trace_path}


def test_homepage_and_static_assets_are_served(env):
    client = TestClient(main_mod.app)
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "Data Agent" in page.text
    assert "/static/app.js" in page.text
    assert "/static/styles.css" in page.text
    assert "/static/favicon.svg" in page.text

    for asset in ("app.js", "styles.css", "favicon.svg"):
        response = client.get(f"/static/{asset}")
        assert response.status_code == 200
        assert len(response.text) > 0


def test_browser_icon_requests_do_not_404(env):
    """浏览器自动请求图标时不能返回 404，否则控制台会报 Failed to load resource。"""
    client = TestClient(main_mod.app)
    for path in ("/favicon.ico", "/apple-touch-icon.png"):
        assert client.get(path).status_code == 204


def test_existing_api_routes_are_not_shadowed(env):
    """静态页注册在 API 之后：/ask、/health、/pending、/feedback 全部照常工作。"""
    client = TestClient(main_mod.app)
    assert client.get("/health").json()["status"] == "ok"

    asked = client.post("/ask", json={"question": "按区域汇总销售额"}).json()
    assert "answer" in asked and "run_id" in asked
    assert isinstance(client.get("/pending").json(), list)
    assert isinstance(client.get("/traces").json(), list)
    assert client.post("/feedback", json={
        "run_id": asked["run_id"], "rating": 1, "comment": "Web 页面回归",
    }).json()["span"] == "feedback"


def test_approval_flow_still_works_through_asgi(env, monkeypatch):
    """页面上的「通过」按钮依赖这条链路，审批前后 run_id 必须一致。"""
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="write"))
    client = TestClient(main_mod.app)

    asked = client.post("/ask", json={"question": "把区域汇总结果保存成图表文件"}).json()
    assert asked["status"] == "WAITING_APPROVAL"
    assert client.get("/pending").json()[0]["run_id"] == asked["run_id"]
    assert client.get(f"/runs/{asked['run_id']}").json()["status"] == "WAITING_APPROVAL"

    approved = client.post("/approve", json={
        "run_id": asked["run_id"], "approved": True,
    }).json()
    assert approved["status"] == "COMPLETED"
    assert approved["run_id"] == asked["run_id"]
    assert approved["replayed_calls"] == 1
    assert list(env["tmp"].rglob("region.svg")), "审批后才真正落盘"
    assert client.post("/approve", json={"run_id": asked["run_id"]}).status_code == 409


def test_traces_run_id_filter_and_default_behaviour(env):
    env["trace_path"].write_text(
        "\n".join(json.dumps(record) for record in [
            {"ts_ms": 1.0, "run_id": "run_a", "span": "run_start"},
            {"ts_ms": 2.0, "run_id": "run_b", "span": "llm"},
            {"ts_ms": 3.0, "run_id": "run_a", "span": "final"},
        ]) + "\n",
        encoding="utf-8",
    )
    client = TestClient(main_mod.app)

    assert [r["span"] for r in client.get(
        "/traces", params={"run_id": "run_a"}).json()] == ["run_start", "final"]
    assert [r["span"] for r in client.get("/traces").json()] == ["run_start", "llm", "final"]
    assert [r["span"] for r in client.get(
        "/traces", params={"limit": 2}).json()] == ["llm", "final"]
    assert client.get("/traces", params={"run_id": "missing"}).json() == []


def test_traces_skips_blank_and_broken_lines(env):
    env["trace_path"].write_text(
        "\n" + json.dumps({"ts_ms": 1.0, "run_id": "run_a", "span": "final"}) + "\n{broken\n",
        encoding="utf-8",
    )
    assert [r["span"] for r in TestClient(main_mod.app).get("/traces").json()] == ["final"]


def test_frontend_has_no_secret_or_sse_endpoint(env):
    client = TestClient(main_mod.app)
    page = client.get("/").text
    script = client.get("/static/app.js").text

    assert "LLM_API_KEY" not in page + script
    assert "textContent" in script
    assert "EventSource" not in script
    assert client.post("/ask/stream").status_code in (404, 405)


def test_artifact_route_previews_approved_chart(env, monkeypatch):
    """审批通过后 written 可经同源路由读回；审批前落盘不存在，不能预览。"""
    monkeypatch.setattr(main_mod, "get_llm", lambda: MockLLM(script="write"))
    client = TestClient(main_mod.app)

    asked = client.post("/ask", json={"question": "把区域汇总结果保存成图表文件"}).json()
    assert asked["status"] == "WAITING_APPROVAL"
    assert client.get("/artifacts/charts/region.svg").status_code == 404

    approved = client.post("/approve", json={"run_id": asked["run_id"]}).json()
    assert approved["status"] == "COMPLETED"
    written = [event["result"]["written"] for event in approved["tool_events"]
               if event["result"].get("written")]
    # mock 轨迹自带 charts/ 前缀，写入时又拼了一次白名单根，written 也带这一层。
    assert written == ["charts/region.svg"]

    response = client.get(f"/artifacts/{written[0]}")
    assert response.status_code == 200
    assert "image/svg+xml" in response.headers["content-type"]
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert "<svg" in response.text


def test_artifact_route_rejects_unsafe_paths(env):
    client = TestClient(main_mod.app)
    for path in ("/artifacts/%2e%2e%2fsecret.json", "/artifacts/evil.png",
                 "/artifacts/missing.svg"):
        assert client.get(path).status_code in (400, 404)


def test_context_panels_wire_existing_apis(env):
    """05/06 面板只消费既有接口：静态契约不能被改坏。"""
    client = TestClient(main_mod.app)
    page = client.get("/").text
    script = client.get("/static/app.js").text

    for element_id in ("session-input", "user-input", "pref-form",
                       "layer-session", "layer-summary", "layer-prefs",
                       "budget-bars", "budget-truncated", "budget-placement"):
        assert element_id in page
    for endpoint in ("/memory", "/preferences", "/ask", "/traces", "/health"):
        assert endpoint in script
    assert "sections" in script and "context_budget" in script
    assert "EventSource" not in script


def test_memory_and_budget_endpoints_back_the_new_panels(env, monkeypatch):
    """页面画出来的每个数字都来自后端报告；无身份时响应形状保持不变。"""
    monkeypatch.setattr(main_mod, "_memory", MemoryStore(env["tmp"] / "memory"))
    client = TestClient(main_mod.app)

    budget = client.get("/health").json()["context_budget"]
    assert set(budget["limits"]) == {"system", "history", "retrieval", "output"}
    assert client.post("/preferences", json={
        "user_id": "u_web", "preferences": {"language": "zh"},
    }).status_code == 200

    asked = client.post("/ask", json={
        "question": "按区域汇总销售额", "session_id": "s_web", "user_id": "u_web",
    }).json()
    context = asked["context"]
    assert context["total_input"] <= context["input_limit"]
    assert set(context["used"]) == {"system", "history", "retrieval"}
    assert context["sections"] and all(
        "position" in section and "tokens" in section for section in context["sections"]
    )
    assert client.post("/ask", json={
        "question": "按区域汇总销售额",
    }).json().get("context") is None

    spans = client.get("/traces", params={"run_id": asked["run_id"]}).json()
    context_spans = [span for span in spans if span["span"] == "context"]
    assert context_spans and "used" in context_spans[0] and "truncated" in context_spans[0]

    snap = client.get("/memory", params={"session_id": "s_web", "user_id": "u_web"}).json()
    assert snap["layers"]["long_term_preferences"] == {"language": "zh"}
    assert snap["layers"]["session_state"]["total_turns"] == 1
    assert snap["budget"]["window"] == budget["window"]
    assert snap["last_context_report"] and "sections" not in snap["last_context_report"]

    # 连问越过最近窗口后，旧轮次折进短期摘要（对应页面「一键连问」）。
    for i in range(5):
        client.post("/ask", json={
            "question": f"第{i}轮区域汇总", "session_id": "s_web", "user_id": "u_web",
        })
    snap2 = client.get("/memory", params={"session_id": "s_web"}).json()
    assert snap2["layers"]["short_term_summary"]["summarized_turns"] > 0


def test_preferences_full_replace_supports_frontend_merge_and_delete(env, monkeypatch):
    """前端合并/删除依赖后端整组覆盖：支持写多项与写空字典清空。"""
    monkeypatch.setattr(main_mod, "_memory", MemoryStore(env["tmp"] / "memory_ui"))
    client = TestClient(main_mod.app)

    assert client.post("/preferences", json={
        "user_id": "u_ui", "preferences": {"language": "zh", "verbosity": "brief"},
    }).status_code == 200
    # 追加一项：回传旧两项 + 新一项
    assert client.post("/preferences", json={
        "user_id": "u_ui", "preferences": {"language": "zh", "verbosity": "brief", "focus": "华东"},
    }).status_code == 200
    snap = client.get("/memory", params={"user_id": "u_ui"}).json()
    assert snap["layers"]["long_term_preferences"] == {
        "language": "zh", "verbosity": "brief", "focus": "华东",
    }

    # 删除一项：回传剔除后的整组；删光则传空字典
    assert client.post("/preferences", json={
        "user_id": "u_ui", "preferences": {"language": "zh", "focus": "华东"},
    }).status_code == 200
    assert client.post("/preferences", json={
        "user_id": "u_ui", "preferences": {},
    }).status_code == 200
    snap = client.get("/memory", params={"user_id": "u_ui"}).json()
    assert snap["layers"]["long_term_preferences"] == {}
