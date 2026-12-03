"""关卡 14：语义缓存与模型分级路由的回归测试。"""
from __future__ import annotations

import json
from pathlib import Path

from agent.cache import SemanticAnswerCache, is_cacheable_question, similarity
from agent.config import settings
from agent.llm import LLMResponse, RoutingLLM, select_model
from agent.loop import _assistant_message, run_agent
from agent.tools import ToolExecutor
from agent.trace import Trace


class CountingLLM:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        if any(m.get("role") == "tool" for m in messages):
            return LLMResponse(content="按区域汇总完成，金额来自 query_sql。",
                               input_tokens=12, output_tokens=8, model="counting")
        return LLMResponse(
            tool_calls=[{"id": "c1", "name": "describe_table", "args": {}}],
            input_tokens=10, output_tokens=2, model="counting",
        )


class EchoLLM:
    def __init__(self, model: str) -> None:
        self.model = model
        self.seen: list[list[dict]] = []

    def complete(self, messages):
        self.seen.append(messages)
        return LLMResponse(content="ok", model=self.model)


def _trace(tmp_path: Path, name: str = "trace.jsonl") -> Trace:
    return Trace(path=str(tmp_path / name))


def _spans(path: Path) -> list[dict]:
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_similarity_and_cacheable_question_rules():
    assert similarity("按区域汇总销售额", "请按区域汇总一下销售额") >= settings.semantic_cache_similarity
    assert similarity("按区域汇总销售额", "销售额最高的产品是哪个") < settings.semantic_cache_similarity
    assert is_cacheable_question("按区域汇总销售额")
    assert not is_cacheable_question("把汇总结果保存成图表 charts/x.svg")
    assert not is_cacheable_question("重复执行上一条查询")


def test_cache_hit_skips_llm_and_tools(tmp_path):
    cache = SemanticAnswerCache(ttl_seconds=60, max_entries=8)
    llm = CountingLLM()
    first = run_agent("按区域汇总销售额", llm, ToolExecutor(),
                      _trace(tmp_path, "first.jsonl"), answer_cache=cache)
    assert not first.get("cache_hit")
    assert llm.calls == 2
    assert [e["name"] for e in first["tool_events"]] == ["describe_table"]

    second = run_agent("请按区域汇总一下销售额", llm, ToolExecutor(),
                       _trace(tmp_path, "second.jsonl"), answer_cache=cache)
    assert second["cache_hit"] is True
    assert second["answer"] == first["answer"]
    assert second["tool_events"] == []
    assert second["tokens"] == 0
    assert second["counters"]["llm_calls"] == 0
    assert llm.calls == 2  # 缓存命中后不再调模型
    assert any(s["span"] == "cache_hit" for s in _spans(tmp_path / "second.jsonl"))


def test_cache_never_stores_write_or_approval_questions():
    cache = SemanticAnswerCache(ttl_seconds=60)
    question = "把区域汇总结果保存成图表文件 charts/region.svg"
    assert not cache.store([{"role": "user", "content": question}], "已保存")
    assert cache.lookup([{"role": "user", "content": question}]) is None
    assert cache.describe()["entries"] == 0


def test_cache_expires(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("agent.cache.time.monotonic", lambda: now[0])
    cache = SemanticAnswerCache(ttl_seconds=10)
    messages = [{"role": "user", "content": "按区域汇总销售额"}]
    assert cache.store(messages, "答案")
    assert cache.lookup(messages) is not None
    now[0] += 11
    assert cache.lookup(messages) is None


def test_router_selects_fast_model_only_for_simple_readonly_questions():
    fast, primary = EchoLLM("fast"), EchoLLM("primary")
    router = RoutingLLM(primary=primary, fast=fast, fast_model="fast")

    simple = [{"role": "system", "content": "规则"},
              {"role": "user", "content": "sales 表有哪些列"}]
    assert router.complete(simple).model == "fast"
    assert len(fast.seen) == 1 and not primary.seen

    complex_q = [{"role": "system", "content": "规则"},
                 {"role": "user", "content": "按区域汇总销售额"}]
    assert router.complete(complex_q).model == "primary"
    assert len(fast.seen) == 1 and len(primary.seen) == 1

    multi_turn = complex_q + [{"role": "tool", "content": "{}"}]
    assert select_model(multi_turn, "fast") == settings.model


def test_reasoning_content_is_preserved_for_thinking_models():
    resp = LLMResponse(tool_calls=[{"id": "c1", "name": "describe_table", "args": {}}],
                       reasoning_content="先看表结构")
    message = _assistant_message(resp)
    assert message["reasoning_content"] == "先看表结构"
    assert message["tool_calls"][0]["id"] == "c1"


def test_llm_span_records_selected_model(tmp_path):
    out = run_agent("按区域汇总销售额", EchoLLM("routed-model"), ToolExecutor(),
                    _trace(tmp_path))
    assert not out.get("error")
    span = next(s for s in _spans(tmp_path / "trace.jsonl") if s["span"] == "llm")
    assert span["model"] == "routed-model"
