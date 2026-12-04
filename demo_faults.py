"""关卡 17：断网 / 模型超时降级的可重复故障预演（只用标准库造故障端点）。

    python demo_faults.py
    python demo_faults.py --out docs/assets/level17_fault_drill.json

三组证据都在同一个进程里跑，语义缓存才能跨轮命中：
1. 缓存兜底：正常模型预热 → 断网重问，命中缓存、零模型调用；
2. 超时降级：主端点故意 sleep，备用端点立即回答，trace 留下 fallback_from；
3. 彻底断网：主备端点都不可达，秒级返回明确 error_kind=connection，不挂死。

脚本只造本地假模型端点，不碰真实 key、不写生产 trace；输出 JSON 可直接贴到演示材料。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="关卡 17 故障预演")
    parser.add_argument("--out", type=Path,
                        default=ROOT / "docs" / "assets" / "level17_fault_drill.json",
                        help="证据 JSON 输出路径")
    parser.add_argument("--timeout", type=float, default=0.5,
                        help="故障端点的模型超时秒数（默认 0.5）")
    return parser.parse_args()


def _make_handler(delay_s: float) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server 接口
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            if delay_s:
                time.sleep(delay_s)
            payload = {
                "id": "chatcmpl-drill",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": "drill-fallback",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant",
                                "content": "降级端点答复：sales 表有 month / region / product / amount 四列。"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 32, "completion_tokens": 24, "total_tokens": 56},
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, BrokenPipeError):
                pass  # 客户端超时主动断开，假端点不必把噪音打到 stderr

        def log_message(self, *_args: Any) -> None:
            return

    return _Handler


class _Server:
    def __init__(self, delay_s: float) -> None:
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(delay_s))
        self.port: int = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self.port}/v1"

    def __exit__(self, *_exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)


def _spans(trace_path: Path, run_id: str) -> list[dict[str, Any]]:
    if not trace_path.exists():
        return []
    spans: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("run_id") == run_id:
            spans.append(record)
    return spans


def main() -> None:
    args = _parse_args()
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    trace_path = out.with_name("level17_fault_traces.jsonl")
    trace_path.write_text("", encoding="utf-8")
    # settings 在 import 时读环境：先备好假 key 与独立 trace 路径，再加载 agent 模块。
    import os
    os.environ["LLM_API_KEY"] = "fault-drill-local-key"
    os.environ["TRACE_PATH"] = str(trace_path)
    sys.path.insert(0, str(ROOT))

    from agent.cache import SemanticAnswerCache
    from agent.llm import ApiLLM, RoutingLLM
    from agent.loop import run_agent
    from agent.tools import ToolExecutor
    from agent.trace import Trace

    executor = ToolExecutor()
    question_cache = "sales 表有哪些列"
    question_llm = "按区域汇总销售额"
    evidence: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeout_s": args.timeout,
        "note": "本地假 OpenAI 端点；不访问真实模型，不消耗真实 key",
        "scenarios": [],
    }

    def record(name: str, result: dict[str, Any], expect: str) -> None:
        spans = _spans(trace_path, result["run_id"])
        evidence["scenarios"].append({
            "name": name,
            "expect": expect,
            "run_id": result["run_id"],
            "answer": result.get("answer", ""),
            "error": bool(result.get("error")),
            "error_kind": result.get("error_kind", ""),
            "cache_hit": bool(result.get("cache_hit")),
            "fallback_from": next((s.get("fallback_from", "") for s in spans
                                   if s["span"] == "llm"), ""),
            "spans": [s["span"] for s in spans],
            "elapsed_ms": spans[-1].get("ts_ms", 0) if spans else 0,
        })

    with _Server(0.0) as ok_url, _Server(3.0) as slow_url:
        dead_url = "http://127.0.0.1:1/v1"

        # 1) 缓存兜底：断网重问，命中缓存时绝不调用模型。
        cache = SemanticAnswerCache(ttl_seconds=120)
        warm = run_agent(question_cache, ApiLLM(model="drill-ok", base_url=ok_url),
                         executor, Trace(), answer_cache=cache)
        assert not warm.get("error"), warm

        class _OfflineLLM:
            def complete(self, _messages: list[dict[str, Any]]) -> None:
                raise ConnectionError("network unreachable (drill)")

        offline = run_agent(question_cache, _OfflineLLM(), executor, Trace(),
                            answer_cache=cache)
        record("cache_fallback", offline, "断网重问命中缓存，answer 保留、零 llm span")

        # 2) 模型超时：主端点 sleep 超过 timeout，备用端点立即接住。
        primary = ApiLLM(model="drill-slow-primary", base_url=slow_url, timeout=args.timeout)
        fast = ApiLLM(model="drill-fast-backup", base_url=ok_url, timeout=2.0)
        router = RoutingLLM(primary=primary, fast=fast, fast_model="drill-fast-backup")
        started = time.perf_counter()
        fallback = run_agent(question_llm, router, executor, Trace())
        record("timeout_fallback", fallback,
               f"主模型 {args.timeout}s 超时后备用模型作答，trace 有 fallback_from")
        evidence["scenarios"][-1]["wall_ms"] = round((time.perf_counter() - started) * 1000, 2)

        # 3) 彻底断网：主备都不可达，明确报错而不是无响应。
        dead_primary = ApiLLM(model="drill-dead-primary", base_url=dead_url,
                              timeout=args.timeout)
        dead_fast = ApiLLM(model="drill-dead-fast", base_url=dead_url,
                           timeout=args.timeout)
        offline_router = RoutingLLM(primary=dead_primary, fast=dead_fast,
                                    fast_model="drill-dead-fast")
        started = time.perf_counter()
        failed = run_agent(question_llm, offline_router, executor, Trace())
        record("offline_explicit", failed,
               "主备均不可达，秒级返回明确 error_kind（SDK 表现可能是 timeout / connection）")
        evidence["scenarios"][-1]["wall_ms"] = round((time.perf_counter() - started) * 1000, 2)

    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    print(f"\n证据已写入 {out}；span 明细 {trace_path}")


if __name__ == "__main__":
    main()
