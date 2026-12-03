"""双层 trace 后端：JSONL 永远写本地，Langfuse 可选开。

span 形状保持不变：{"ts_ms", "run_id", "span", **fields}。
关卡 4 新增字段仍然是 **fields 里的扩展：latency_ms / cost_usd / rating / comment。
观测是旁路，不是依赖：Langfuse 未安装、未配置或上报失败都不能打断主链路。
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
import warnings
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import settings

_WARNED: set[str] = set()


def _warn(key: str, message: str) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        warnings.warn(message, RuntimeWarning, stacklevel=2)


def _first(record: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if record.get(key) is not None:
            return record[key]
    return None


def _trace_attributes() -> Any:
    """v3+ 用 propagate_attributes 给 trace 打 user_id / trace_name；v2 不需要。"""
    kwargs: dict[str, Any] = {"trace_name": "agent_run"}
    if settings.langfuse_user_id:
        kwargs["user_id"] = settings.langfuse_user_id
    try:
        from langfuse import propagate_attributes
    except ImportError:
        return nullcontext()
    return propagate_attributes(**kwargs)


def _langfuse_trace_id(run_id: str) -> str:
    """v3+ 底层是 OpenTelemetry：trace_id 必须是 32 位十六进制字符串。

    本地 run_id 只有 12 位；十六进制的左侧补零，其它自定义 id 用 md5 稳定映射。
    """
    try:
        int(run_id, 16)
        return run_id.rjust(32, "0")
    except ValueError:
        return hashlib.md5(run_id.encode("utf-8")).hexdigest()


def _new_langfuse_client() -> Any | None:
    if not settings.langfuse_enabled:
        return None
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        _warn("langfuse-key", "LANGFUSE_ENABLED=true 但缺少 "
              "LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY，跳过 Langfuse 后端")
        return None
    try:
        from langfuse import Langfuse
    except ImportError:
        _warn("langfuse-dep", "未安装 langfuse（pip install langfuse），"
              "跳过 Langfuse 后端；JSONL span 仍可用")
        return None
    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
    )


class JsonlBackend:
    """原样落盘，保持关卡 4 之前的所有行为。"""

    def __init__(self, path: str) -> None:
        self.path = path

    def write(self, record: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def flush(self) -> None:
        return None


class LangfuseBackend:
    """把同一条 span 记录翻成 Langfuse observation / score。

    兼容两套 SDK：
    - v2：client.trace() -> trace.span/generation，client.score()；
    - v3+（含 5.x）：client.start_observation(name=..., as_type=...).end()，
      client.create_score()，trace 级 user_id 走 propagate_attributes。
    llm 一律走 generation（带 usage 与成本），其余 span 走 span，feedback 走 score。
    """

    def __init__(self, run_id: str, client: Any | None = None) -> None:
        self.run_id = run_id
        self.trace_id = _langfuse_trace_id(run_id)
        self._started_at = datetime.now(timezone.utc)
        self.client = client if client is not None else _new_langfuse_client()
        self.trace: Any | None = None
        self._v2 = self.client is not None and hasattr(self.client, "trace")
        self._v5 = (self.client is not None and not self._v2
                    and hasattr(self.client, "start_observation"))
        if self.client is None:
            return
        if not (self._v2 or self._v5):
            _warn("langfuse-api", "Langfuse SDK 既没有 trace()（v2）也没有 "
                  "start_observation()（v3+），跳过上报")
            self.client = None
            return
        if not self._v2:
            return  # v3+ 没有独立 trace 对象，用 trace_context 指定同一个 trace_id
        kwargs: dict[str, Any] = {
            "id": run_id,
            "name": "agent_run",
            "metadata": {"impl": settings.agent_impl, "model": settings.model},
        }
        if settings.langfuse_user_id:
            kwargs["user_id"] = settings.langfuse_user_id
        try:
            self.trace = self.client.trace(**kwargs)
        except Exception as exc:
            _warn("langfuse-trace", f"Langfuse trace 创建失败，跳过上报：{exc}")
            self.client = None

    def write(self, record: dict[str, Any]) -> None:
        if self.client is None:
            return
        name = record["span"]
        if name == "feedback":
            self._score(record)
            return

        start = self._started_at + timedelta(milliseconds=float(record["ts_ms"]))
        end = start + timedelta(milliseconds=float(record.get("latency_ms", 0)))
        metadata = {k: v for k, v in record.items()
                    if k not in ("ts_ms", "run_id", "span")}
        if self._v5:
            # v3+ 的 start_observation 不接受 start_time/end_time，放进 metadata 保住时间信息
            metadata["started_at"] = start.isoformat()
            metadata["ended_at"] = end.isoformat()
        kwargs: dict[str, Any] = {
            "name": name,
            "metadata": metadata,
            "level": self._level(name, record),
            "input": _first(record, ("question", "args", "tool")),
            "output": _first(record, ("answer", "tool_calls", "error", "detail", "reason")),
        }
        if self._v2:
            kwargs.update(start_time=start, end_time=end)
        if name == "llm":
            in_tokens = int(record.get("input_tokens", 0) or 0)
            out_tokens = int(record.get("output_tokens", 0) or 0)
            kwargs.update(
                model=record.get("model") or settings.model,
                usage={
                    "input": in_tokens,
                    "output": out_tokens,
                    "total": in_tokens + out_tokens,
                    "input_cost": record.get("input_cost_usd", 0.0),
                    "output_cost": record.get("output_cost_usd", 0.0),
                    "total_cost": record.get("cost_usd", 0.0),
                },
            )
            self._observation("generation", **kwargs)
        else:
            self._observation("span", **kwargs)

    def _score(self, record: dict[str, Any]) -> None:
        payload: dict[str, Any] = {
            "trace_id": self.run_id,
            "name": "user_feedback",
            "value": float(record.get("rating", 0) or 0),
            "comment": str(record.get("comment", "")),
        }
        try:
            if self._v5:
                self.client.create_score(**{**payload, "trace_id": self.trace_id})
            else:
                self.client.score(**payload)
        except Exception as exc:
            _warn("langfuse-score", f"Langfuse 用户反馈上报失败：{exc}")

    def _observation(self, kind: str, **kwargs: Any) -> None:
        try:
            if self._v5:
                payload: dict[str, Any] = {
                    "name": kwargs["name"],
                    "as_type": kind,
                    "trace_context": {"trace_id": self.trace_id},
                    "input": kwargs.get("input"),
                    "output": kwargs.get("output"),
                    "metadata": kwargs.get("metadata"),
                    "level": kwargs.get("level"),
                }
                if kind == "generation":
                    usage = kwargs.get("usage", {})
                    payload.update(
                        model=kwargs.get("model"),
                        usage_details={
                            "input": int(usage.get("input", 0)),
                            "output": int(usage.get("output", 0)),
                            "total": int(usage.get("total", 0)),
                        },
                        cost_details={
                            "input": float(usage.get("input_cost", 0)),
                            "output": float(usage.get("output_cost", 0)),
                            "total": float(usage.get("total_cost", 0)),
                        },
                    )
                with _trace_attributes():
                    observation = self.client.start_observation(**payload)
                    observation.end()
                return
            if self.trace is not None:
                target, extra = self.trace, {}
            else:
                target, extra = self.client, {"trace_id": self.run_id}
            getattr(target, kind)(**kwargs, **extra)
        except Exception as exc:
            _warn(f"langfuse-{kind}", f"Langfuse {kind} 上报失败：{exc}")

    @staticmethod
    def _level(name: str, record: dict[str, Any]) -> str:
        if (name in ("llm_error", "sandbox_violation")
                or record.get("event") in ("prompt_injection_blocked", "budget_exceeded")
                or record.get("ok") is False):
            return "ERROR"
        if name == "approval_required":
            return "WARNING"
        return "DEFAULT"

    def flush(self) -> None:
        if self.client is None:
            return
        try:
            self.client.flush()
        except Exception as exc:
            _warn("langfuse-flush", f"Langfuse flush 失败：{exc}")


class Trace:
    def __init__(self, run_id: str | None = None, path: str | None = None, *,
                 elapsed_offset_ms: float = 0.0,
                 langfuse_client: Any | None = None,
                 backends: list[Any] | None = None) -> None:
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.path = path or settings.trace_path
        # 关卡 7：审批恢复会新建 Trace 对象，但沿用同一个 run_id。
        # 把时间轴对齐到暂停点，span 的 ts_ms 才不会从 0 重新开始。
        self._t0 = time.perf_counter() - float(elapsed_offset_ms) / 1000
        self._last_ms = float(elapsed_offset_ms)
        self.backends = list(backends) if backends is not None else [JsonlBackend(self.path)]
        self.langfuse_trace_id: str | None = None
        if backends is None and (langfuse_client is not None or settings.langfuse_enabled):
            backend = LangfuseBackend(self.run_id, client=langfuse_client)
            self.backends.append(backend)
            self.langfuse_trace_id = backend.trace_id

    def elapsed_ms(self) -> float:
        """本条 trace 从创建到现在的墙钟耗时（毫秒）。"""
        return round((time.perf_counter() - self._t0) * 1000, 2)

    def span(self, name: str, **fields: Any) -> dict[str, Any]:
        ts_ms = self.elapsed_ms()
        if "latency_ms" not in fields:
            fields["latency_ms"] = round(ts_ms - self._last_ms, 2)
        self._last_ms = ts_ms
        record: dict[str, Any] = {
            "ts_ms": ts_ms,
            "run_id": self.run_id,
            "span": name,
            **fields,
        }
        if name == "llm":
            self._add_cost(record)
        for backend in self.backends:
            try:
                backend.write(record)
            except Exception as exc:
                _warn("trace-backend", f"trace 后端写入失败（不影响主链路）：{exc}")
        return record

    @staticmethod
    def _add_cost(record: dict[str, Any]) -> None:
        """单价来自配置（每百万 token），默认 0 表示未定价，不内置过时报价。"""
        price_in = float(settings.input_price_per_million)
        price_out = float(settings.output_price_per_million)
        in_tokens = int(record.get("input_tokens", 0) or 0)
        out_tokens = int(record.get("output_tokens", 0) or 0)
        record["input_cost_usd"] = round(in_tokens * price_in / 1_000_000, 6)
        record["output_cost_usd"] = round(out_tokens * price_out / 1_000_000, 6)
        record["cost_usd"] = round(
            record["input_cost_usd"] + record["output_cost_usd"], 6)
        record["cost_priced"] = bool(price_in or price_out)

    def feedback(self, rating: float, comment: str = "") -> dict[str, Any]:
        """记录用户反馈；Langfuse 后端会转成名为 user_feedback 的 score。"""
        return self.span("feedback", rating=rating, comment=comment)

    def summary(self) -> dict[str, Any]:
        for backend in self.backends:
            try:
                backend.flush()
            except Exception:
                pass
        return {"run_id": self.run_id, "trace_path": self.path}
