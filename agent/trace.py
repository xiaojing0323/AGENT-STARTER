"""极简 JSONL trace。第一天就埋点，事后补等于观测不到当时的失败现场。

生产环境请换 Langfuse / OpenTelemetry；这里保留同样的 span 数据形状，
迁移时只改这一处。TODO(关卡 4): 接 Langfuse，补 token 成本与 p95 看板。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .config import settings


class Trace:
    def __init__(self, run_id: str | None = None, path: str | None = None) -> None:
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.path = path or settings.trace_path
        self._t0 = time.perf_counter()

    def span(self, name: str, **fields: Any) -> dict[str, Any]:
        record = {
            "ts_ms": round((time.perf_counter() - self._t0) * 1000, 2),
            "run_id": self.run_id,
            "span": name,
            **fields,
        }
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record

    def summary(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "trace_path": self.path}
