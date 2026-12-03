"""关卡 11：线上失败样本回流到回归集。

流程：traces.jsonl（/feedback 写入的评分 span + 运行错误 span）
  -> evals/regression_candidates.jsonl（疑似失败，待人工确认）
  -> evals/regression_set.jsonl（回归集；needs_label=true，标注前不计分）

设计要点：不自动把用户反馈变成断言。自动化的只有「捞出来 + 去重 + 建草稿」，
expected_tools / expected_contains / trajectory 必须人工补齐后把 needs_label 改成 false。
Web 演示台的评分是 1=有帮助、0=不准确，因此默认只收 rating<=0；
5 分制线上请传 --max-rating 2。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACES = ROOT / "traces.jsonl"
DEFAULT_CANDIDATES = Path(__file__).with_name("regression_candidates.jsonl")
DEFAULT_REGRESSION = Path(__file__).with_name("regression_set.jsonl")
COMMENT_KEYWORDS = ("不准确", "错误", "答非所问", "wrong", "bad answer")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def _candidate_id(question: str) -> str:
    digest = hashlib.sha1(question.encode("utf-8")).hexdigest()[:10]
    return f"fb_{digest}"


def collect_candidates(spans: list[dict[str, Any]], *, max_rating: float = 0,
                       use_comment_keywords: bool = True) -> list[dict[str, Any]]:
    """按 run_id 聚合 trace span，筛出负反馈或运行错误；同一问题只保留一条。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for span in spans:
        run_id = str(span.get("run_id", ""))
        if run_id:
            grouped.setdefault(run_id, []).append(span)

    by_question: dict[str, dict[str, Any]] = {}
    for run_id, records in grouped.items():
        feedbacks = [r for r in records if r.get("span") == "feedback"]
        ratings = [float(r.get("rating", 0) or 0) for r in feedbacks]
        comments = " ".join(str(r.get("comment", "")) for r in feedbacks)
        has_bad_comment = use_comment_keywords and any(
            keyword in comments.lower() for keyword in COMMENT_KEYWORDS)
        errors = [
            r for r in records
            if r.get("span") == "llm_error"
            or (r.get("span") == "guardrail"
                and r.get("event") == "budget_exceeded")
        ]
        negative = bool(ratings and min(ratings) <= max_rating) or has_bad_comment
        if not negative and not errors:
            continue
        question = next((r.get("question", "") for r in records
                         if r.get("span") == "run_start"), "")
        if not question:  # 没有原始问题就无法回流成可运行用例
            continue
        answer = next((r.get("answer", "") for r in records
                       if r.get("span") == "final"), "")
        answer = answer or next((r.get("error", "") for r in errors), "")
        candidate = {
            "id": _candidate_id(question),
            "run_id": run_id,
            "question": question,
            "answer": answer,
            "rating": min(ratings) if ratings else None,
            "comment": comments.strip(),
            "reason": "negative_feedback" if negative else "runtime_error",
        }
        by_question.setdefault(question, candidate)
    return list(by_question.values())


def promote(candidate_id: str, *, candidates_path: Path = DEFAULT_CANDIDATES,
            regression_path: Path = DEFAULT_REGRESSION) -> dict[str, Any]:
    """把已确认的候选写入回归集草稿；重复问题幂等，标注前不参与指标。"""
    candidate = next((row for row in _read_jsonl(candidates_path)
                      if row["id"] == candidate_id or row["run_id"] == candidate_id), None)
    if candidate is None:
        raise ValueError(f"候选 {candidate_id} 不存在，请先运行 collect")

    rows = _read_jsonl(regression_path)
    if any(row["question"] == candidate["question"] for row in rows):
        return {"promoted": False, "reason": "duplicate_question", "id": candidate["id"]}

    rows.append({
        "id": candidate["id"],
        "question": candidate["question"],
        "expected_tools": [],
        "expected_contains": [],
        "should_require_approval": False,
        "category": "online_failure",
        "needs_label": True,
        "source": {"run_id": candidate["run_id"], "rating": candidate["rating"],
                   "reason": candidate["reason"], "answer": candidate["answer"]},
    })
    _write_jsonl(regression_path, rows)
    return {"promoted": True, "id": candidate["id"], "path": str(regression_path)}


def main(argv: list[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces", type=Path, default=DEFAULT_TRACES)
    parser.add_argument("--out", type=Path, default=DEFAULT_CANDIDATES)
    parser.add_argument("--regression", type=Path, default=DEFAULT_REGRESSION)
    parser.add_argument("--max-rating", type=float, default=0,
                        help="评分 <= 该值视为负反馈；Web 0/1 制用 0，5 分制建议 2")
    parser.add_argument("--ignore-comments", action="store_true",
                        help="不按评论关键词（不准确/错误…）识别负反馈")
    parser.add_argument("--promote", metavar="CANDIDATE_ID",
                        help="把已确认候选写入回归集（幂等，标注前不计分）")
    args = parser.parse_args(argv)

    if args.promote:
        result = promote(args.promote, candidates_path=args.out,
                         regression_path=args.regression)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result

    candidates = collect_candidates(
        _read_jsonl(args.traces), max_rating=args.max_rating,
        use_comment_keywords=not args.ignore_comments)
    _write_jsonl(args.out, candidates)
    result = {"candidates": len(candidates), "path": str(args.out),
              "ids": [c["id"] for c in candidates]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    main()
