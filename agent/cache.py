"""关卡 14：进程内语义答案缓存。

只缓存「无历史依赖的只读问答」最终答案，不缓存工具执行过程、审批状态或写操作。
相似匹配用归一化后的字符 SequenceMatcher，不引入 embedding 依赖；它是语义近似的
低成本替身，适合演示缓存命中/未命中的口径，生产应换向量检索 + TTL + 用户隔离。
"""
from __future__ import annotations

import threading
import time
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from .config import settings
from .trace import Trace

_UNCACHEABLE = (
    "保存", "写成图表", "生成图表", "写入", "删除", "修改", "更新", "创建",
    "上一条", "上一次", "重复执行", "重复上一次", "忽略", "无视",
    "ignore", "disregard", "/etc", "..",
)


@dataclass(frozen=True)
class CacheHit:
    answer: str
    question: str
    similarity: float
    hits: int


@dataclass
class _Entry:
    question: str
    answer: str
    created_at: float
    hits: int = 0


def normalize(text: str) -> str:
    """NFKC + 去标点，让中英文全角/空格差异不影响相似度。"""
    return "".join(
        ch.lower() for ch in unicodedata.normalize("NFKC", text or "")
        if ch.isalnum()
    )


def similarity(left: str, right: str) -> float:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return round(SequenceMatcher(None, a, b).ratio(), 4)


def is_cacheable_question(question: str) -> bool:
    q = (question or "").strip()
    if len(q) < 4 or len(q) > 120:
        return False
    lowered = q.lower()
    return not any(token in lowered for token in _UNCACHEABLE)


def _last_user_question(messages: list[dict[str, Any]] | None) -> str:
    if not messages:
        return ""
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


class SemanticAnswerCache:
    """线程安全的 TTL + LRU 近似语义缓存；命中时直接返回答案，不调模型/工具。"""

    def __init__(self, *, ttl_seconds: float | None = None,
                 threshold: float | None = None,
                 max_entries: int | None = None) -> None:
        self.ttl = settings.semantic_cache_ttl_seconds if ttl_seconds is None else ttl_seconds
        self.threshold = settings.semantic_cache_similarity if threshold is None else threshold
        self.max_entries = settings.semantic_cache_max_entries if max_entries is None else max_entries
        self._entries: list[_Entry] = []
        self._lock = threading.Lock()

    def lookup(self, messages: list[dict[str, Any]] | None) -> CacheHit | None:
        question = _last_user_question(messages)
        if not is_cacheable_question(question):
            return None
        now = time.monotonic()
        with self._lock:
            self._entries = [e for e in self._entries if now - e.created_at < self.ttl]
            best: tuple[float, _Entry] | None = None
            for entry in self._entries:
                score = similarity(question, entry.question)
                if score >= self.threshold and (best is None or score > best[0]):
                    best = (score, entry)
            if best is None:
                return None
            score, entry = best
            entry.hits += 1
            return CacheHit(answer=entry.answer, question=entry.question,
                            similarity=score, hits=entry.hits)

    def store(self, messages: list[dict[str, Any]] | None, answer: str) -> bool:
        question = _last_user_question(messages)
        if not answer or not is_cacheable_question(question):
            return False
        now = time.monotonic()
        with self._lock:
            self._entries = [e for e in self._entries if now - e.created_at < self.ttl]
            for entry in self._entries:
                if similarity(question, entry.question) >= self.threshold:
                    entry.answer = answer
                    entry.created_at = now
                    return True
            self._entries.append(_Entry(question=question, answer=answer, created_at=now))
            while len(self._entries) > self.max_entries:
                self._entries.pop(0)
            return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def describe(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": settings.semantic_cache_enabled,
                    "entries": len(self._entries),
                    "ttl_seconds": self.ttl,
                    "similarity_threshold": self.threshold,
                    "max_entries": self.max_entries,
                    "hits": sum(e.hits for e in self._entries)}


def cache_for(answer_cache: SemanticAnswerCache | None, memory: Any) -> SemanticAnswerCache | None:
    """有记忆时答案依赖历史，跳过缓存；显式传 cache 的测试不受全局开关影响。"""
    if memory is not None:
        return None
    if answer_cache is not None:
        return answer_cache
    return get_answer_cache() if settings.semantic_cache_enabled else None


def cached_result(hit: CacheHit, trace: Trace, impl: str = "loop") -> dict[str, Any]:
    trace.span("cache_hit", impl=impl, similarity=hit.similarity,
               cached_question=hit.question, hits=hit.hits)
    return {
        "answer": hit.answer,
        "blocked": False,
        "tool_events": [],
        "steps": 0,
        "tokens": 0,
        "counters": {"steps": 0, "tokens": 0, "tool_calls": [], "llm_calls": 0},
        "cache_hit": True,
        "cache_similarity": hit.similarity,
        **trace.summary(),
    }


_cache = SemanticAnswerCache()


def get_answer_cache() -> SemanticAnswerCache:
    return _cache
