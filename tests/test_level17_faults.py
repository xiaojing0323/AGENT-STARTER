"""关卡 17：断网 / 超时降级的单元回归。运行：pytest -q tests/test_level17_faults.py"""
import json
from pathlib import Path

from agent.cache import SemanticAnswerCache
from agent.llm import LLMResponse, RoutingLLM, llm_error_kind
from agent.loop import run_agent
from agent.tools import ToolExecutor
from agent.trace import Trace


class _BoomLLM:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.calls = 0

    def complete(self, _messages: list[dict]) -> LLMResponse:
        self.calls += 1
        raise self.exc


class _EchoLLM:
    def __init__(self, model: str = "backup") -> None:
        self.model = model
        self.calls = 0

    def complete(self, _messages: list[dict]) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content="备用模型已接住", model=self.model)


def _spans(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def test_llm_error_kind_classifies_sdk_failures():
    assert llm_error_kind(TimeoutError("Request timed out.")) == "timeout"
    assert llm_error_kind(ConnectionError("connection refused")) == "connection"
    assert llm_error_kind(PermissionError("bad key")) == "auth"
    assert llm_error_kind(ValueError("bad json")) == "other"


def test_primary_timeout_falls_back_and_records_fallback_from(tmp_path):
    trace_path = tmp_path / "trace.jsonl"
    fast = _EchoLLM()
    router = RoutingLLM(primary=_BoomLLM(TimeoutError("Request timed out.")),
                        fast=fast, fast_model="backup")

    out = run_agent("按区域汇总销售额", router, ToolExecutor(), Trace(path=str(trace_path)))

    assert not out.get("error")
    assert out["answer"] == "备用模型已接住"
    assert fast.calls == 1
    llm_spans = [s for s in _spans(trace_path) if s["span"] == "llm"]
    assert len(llm_spans) == 1
    assert llm_spans[0]["fallback_from"]


def test_all_models_down_returns_explicit_error_without_hanging(tmp_path):
    trace_path = tmp_path / "trace.jsonl"
    router = RoutingLLM(primary=_BoomLLM(ConnectionError("network unreachable")),
                        fast=_BoomLLM(ConnectionError("network unreachable")),
                        fast_model="backup")

    out = run_agent("按区域汇总销售额", router, ToolExecutor(), Trace(path=str(trace_path)))

    assert out["error"] is True
    assert out["error_kind"] == "connection"
    assert "模型调用失败" in out["answer"]
    error_spans = [s for s in _spans(trace_path) if s["span"] == "llm_error"]
    assert len(error_spans) == 1
    assert error_spans[0]["error_kind"] == "connection"


def test_cache_fallback_skips_llm_offline(tmp_path):
    cache = SemanticAnswerCache(ttl_seconds=30)
    question = "sales 表有哪些列"
    executor = ToolExecutor()

    warm = run_agent(question, _EchoLLM(), executor, Trace(path=str(tmp_path / "warm.jsonl")),
                     answer_cache=cache)
    assert not warm.get("error")

    offline = _BoomLLM(ConnectionError("offline"))
    cached = run_agent(question, offline, executor,
                       Trace(path=str(tmp_path / "cached.jsonl")), answer_cache=cache)

    assert cached.get("cache_hit") is True
    assert cached["answer"] == warm["answer"]
    assert offline.calls == 0
    assert [s["span"] for s in _spans(tmp_path / "cached.jsonl")] == [
        "guardrail", "run_start", "cache_hit"]
