"""成本 / 延迟基准。中小厂面试高频题就是「把它做到更便宜更快，且不掉质量」。

    python bench.py --n 20 --impl loop
    python bench.py --n 20 --impl graph
    python bench.py --n 20 --input-price 2 --output-price 8 --daily-requests 1000

数据全部从 trace 里取，而不是自己估：这正是面试里「用可观测数据做成本决策」的证据。
单价请按模型厂商当前官方价格填写（每百万 token），脚本不内置任何价格，
避免把过时报价当成事实写进报告。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from agent.config import settings  # noqa: E402
from agent.llm import get_llm  # noqa: E402
from agent.loop import run_agent  # noqa: E402
from agent.tools import ToolExecutor  # noqa: E402
from agent.trace import Trace  # noqa: E402


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((len(ordered) - 1) * q)))
    return round(ordered[idx], 2)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20, help="请求数")
    ap.add_argument("--impl", choices=["loop", "graph"], default="loop")
    ap.add_argument("--input-price", type=float, default=0.0, help="主模型每百万输入 token 单价")
    ap.add_argument("--output-price", type=float, default=0.0, help="主模型每百万输出 token 单价")
    ap.add_argument("--fast-input-price", type=float, default=0.0,
                    help="快模型每百万输入 token 单价，0 表示沿用主模型")
    ap.add_argument("--fast-output-price", type=float, default=0.0,
                    help="快模型每百万输出 token 单价，0 表示沿用主模型")
    ap.add_argument("--daily-requests", type=int, default=1000, help="日请求量，用于月成本外推")
    ap.add_argument("--questions", type=Path, default=None,
                    help="自定义问题 JSONL（每行含 question），用于可重复的缓存/路由对比")
    ap.add_argument("--tag", default="", help="产物文件名后缀，避免覆盖历史基线")
    args = ap.parse_args()

    questions_path = args.questions or ROOT / "evals" / "golden_set.jsonl"
    questions = [json.loads(line)["question"] for line in
                 questions_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    questions = (questions * ((args.n // len(questions)) + 1))[:args.n]

    suffix = f"_{args.tag}" if args.tag else ""
    trace_path = ROOT / f"bench_traces{suffix}.jsonl"
    trace_path.unlink(missing_ok=True)
    executor = ToolExecutor()
    llm = get_llm()
    latencies: list[float] = []
    blocked = 0
    errors = 0
    cache_hits = 0

    for q in questions:
        trace = Trace(path=str(trace_path))
        t0 = time.perf_counter()
        out = _run(q, args.impl, llm, executor, trace)
        latencies.append((time.perf_counter() - t0) * 1000)
        blocked += int(bool(out.get("blocked")))
        errors += int(bool(out.get("error")))
        cache_hits += int(bool(out.get("cache_hit")))

    spans = [json.loads(line) for line in
             trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    llm_spans = [s for s in spans if s["span"] == "llm"]
    tool_spans = [s for s in spans if s["span"] == "tool"]
    in_tokens = sum(s.get("input_tokens", 0) for s in llm_spans)
    out_tokens = sum(s.get("output_tokens", 0) for s in llm_spans)
    tool_lat = [s.get("latency_ms", 0) for s in tool_spans]
    models: dict[str, int] = {}
    for span in llm_spans:
        name = span.get("model") or settings.model
        models[name] = models.get(name, 0) + 1

    n = max(1, args.n)
    fast_in = args.fast_input_price or args.input_price
    fast_out = args.fast_output_price or args.output_price
    prices = {
        settings.model: (args.input_price, args.output_price),
        settings.llm_fast_model: (fast_in, fast_out),
    }
    result = {
        "impl": args.impl,
        "llm_mode": settings.llm_mode,
        "requests": args.n,
        "blocked": blocked,
        "errors": errors,
        "cache_hits": cache_hits,
        "cache_hit_rate": round(cache_hits / n, 3),
        "model_calls": models,
        "routing_enabled": settings.routing_enabled,
        "fast_model": settings.llm_fast_model,
        "latency_p50_ms": pct(latencies, 0.50),
        "latency_p95_ms": pct(latencies, 0.95),
        "tool_p95_ms": pct(tool_lat, 0.95),
        "avg_input_tokens": round(in_tokens / n, 1),
        "avg_output_tokens": round(out_tokens / n, 1),
        "avg_total_tokens": round((in_tokens + out_tokens) / n, 1),
        "price_per_million_input": args.input_price,
        "price_per_million_output": args.output_price,
        "daily_requests": args.daily_requests,
    }

    if args.input_price or args.output_price:
        total_cost = sum(
            span.get("input_tokens", 0) * prices.get(span.get("model") or settings.model,
                                                      (args.input_price, args.output_price))[0]
            + span.get("output_tokens", 0) * prices.get(span.get("model") or settings.model,
                                                        (args.input_price, args.output_price))[1]
            for span in llm_spans
        ) / 1_000_000
        per_req = total_cost / n
        result["total_cost_usd"] = round(total_cost, 6)
        result["cost_per_request"] = round(per_req, 6)
        result["monthly_cost_estimate"] = round(per_req * args.daily_requests * 30, 2)
    else:
        result["cost_per_request"] = None
        result["monthly_cost_estimate"] = None
        result["note"] = "未传单价，成本字段为空；请按厂商当前官方价格重跑"

    out_file = ROOT / f"bench_results{suffix}.json"
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {out_file.name}，可直接填进 DEPLOYMENT.md")


def _run(question: str, impl: str, llm, executor, trace: Trace) -> dict:
    if impl == "graph":
        from agent.graph import run_agent_graph
        return run_agent_graph(question, llm, executor, trace)
    return run_agent(question, llm, executor, trace)


if __name__ == "__main__":
    main()
