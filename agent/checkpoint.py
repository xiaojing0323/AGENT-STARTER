"""关卡 7 的 checkpointer：把审批断点落盘，并保证一次运行只被恢复一次。

设计取舍（面试常问）：
- 为什么不用内存 dict：`/ask` 与 `/approve` 是两次 HTTP 请求，进程重启后内存状态全丢，
  待审批任务就变成孤儿。生产换 Redis / DB，这里用 JSON 文件讲清「断点里到底存什么」。
- 为什么要原子 claim：两个审批人同时点「通过」会让不可逆工具执行两次。
  用进程内 RLock + 跨进程 `O_EXCL` 锁文件，把「读状态 → 判定 → 改状态」包成一个事务。
- 为什么要 RESUMING 和租约：恢复过程可能中途崩溃，状态会卡在 RESUMING。
  超过 `APPROVAL_LEASE_SECONDS` 后允许 `force=true` 抢占回 WAITING_APPROVAL，
  重放时靠幂等键 / 已落盘的执行结果阻止重复副作用。

状态机：

    WAITING_APPROVAL ──approve(false)──> REJECTED (终态)
           │
           └──approve(true)──> RESUMING ──> COMPLETED / FAILED (终态)
                                  │
                                  └──崩溃 + 租约到期 + force=true──> 回到 WAITING_APPROVAL
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import settings

ROOT = Path(__file__).resolve().parents[1]
VERSION = 1

WAITING = "WAITING_APPROVAL"
RESUMING = "RESUMING"
COMPLETED = "COMPLETED"
REJECTED = "REJECTED"
FAILED = "FAILED"
TERMINAL_STATUSES = frozenset({COMPLETED, REJECTED, FAILED})

_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class CheckpointError(Exception):
    """checkpoint 基类异常。"""


class CheckpointNotFound(CheckpointError):
    """run_id 没有对应的断点（没触发审批 / 已清理）。"""


class CheckpointBusy(CheckpointError):
    """拿不到跨进程锁。"""


class CheckpointConflict(CheckpointError):
    """状态机拒绝本次审批：已结束、正在恢复，或租约未到期。"""

    def __init__(self, run_id: str, status: str, hint: str = "") -> None:
        self.run_id = run_id
        self.status = status
        message = f"运行 {run_id} 当前状态为 {status}，不能重复审批"
        super().__init__(f"{message}。{hint}" if hint else message)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_ts(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


class _FileLock:
    """跨进程互斥锁：O_EXCL 创建锁文件 + 陈旧锁清理，Windows / POSIX 都可用。"""

    def __init__(self, path: Path, *, timeout_s: float = 5.0, stale_s: float = 30.0) -> None:
        self.path = path
        self.timeout_s = timeout_s
        self.stale_s = stale_s
        self.fd: int | None = None

    def __enter__(self) -> _FileLock:
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale_s:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() >= deadline:
                    raise CheckpointBusy(f"checkpoint 锁 {self.path.name} 超时，请稍后重试")
                time.sleep(0.01)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class CheckpointStore:
    """基于 JSON 文件的 checkpointer：每个 run_id 一个文件，原子写、带状态机。"""

    def __init__(self, path: str | Path | None = None, *,
                 lease_seconds: float | None = None) -> None:
        raw = Path(path or settings.checkpoint_dir)
        self.dir = raw if raw.is_absolute() else ROOT / raw
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = float(
            lease_seconds if lease_seconds is not None else settings.approval_lease_seconds
        )
        self._lock = threading.RLock()

    def path_of(self, run_id: str) -> Path:
        if not _RUN_ID.fullmatch(run_id or ""):
            raise CheckpointError("非法 run_id")
        return self.dir / f"{run_id}.json"

    def _lock_file(self, run_id: str) -> Path:
        return self.dir / f".{run_id}.lock"

    def _read(self, run_id: str) -> dict[str, Any] | None:
        path = self.path_of(run_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"checkpoint {run_id} 损坏：{exc}") from exc

    def _write(self, record: dict[str, Any]) -> dict[str, Any]:
        record = {**record, "updated_at": _utcnow()}
        path = self.path_of(record["run_id"])
        # 先写临时文件再 os.replace：审批时不会出现「半个 JSON」的断点。
        tmp = path.with_name(f".{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(
            json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        os.replace(tmp, path)
        return record

    def save(self, record: dict[str, Any]) -> dict[str, Any]:
        run_id = record.get("run_id", "")
        self.path_of(run_id)
        with self._lock, _FileLock(self._lock_file(run_id)):
            return self._write(record)

    def load(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._read(run_id)

    def claim(self, run_id: str, *, approved: bool,
              force: bool = False) -> tuple[dict[str, Any], str]:
        """原子地把 WAITING_APPROVAL 认领为 RESUMING（或 REJECTED）。

        返回 `(checkpoint, decision)`，decision 为 "approve" / "reject"。
        终态、并发恢复、租约未到期的抢占都会抛 CheckpointConflict。
        """
        with self._lock, _FileLock(self._lock_file(run_id)):
            cp = self._read(run_id)
            if cp is None:
                raise CheckpointNotFound(f"没有找到 run_id={run_id} 的审批断点")
            status = cp.get("status")
            if status == RESUMING:
                if not (force and self._lease_expired(cp)):
                    raise CheckpointConflict(
                        run_id, status,
                        f"恢复可能被中断；超过 {self.lease_seconds:g}s 未完成可用 force=true "
                        "抢占，重放时幂等键 / 已落盘结果会阻止重复副作用",
                    )
                cp = {**cp, "status": WAITING,
                      "reclaim_count": cp.get("reclaim_count", 0) + 1,
                      "reclaim_at": _utcnow()}
            elif status in TERMINAL_STATUSES:
                raise CheckpointConflict(run_id, status, "终态不可再次审批")
            elif status != WAITING:
                raise CheckpointConflict(run_id, status or "UNKNOWN")

            if not approved:
                cp = self._write({**cp, "status": REJECTED,
                                  "decision": "rejected", "decision_at": _utcnow()})
                return cp, "reject"
            # 注意：抢占时不能清空 executed_result —— 那是上一次恢复已产生的副作用凭证。
            cp = self._write({**cp, "status": RESUMING,
                              "decision": "approved", "decision_at": _utcnow(),
                              "resume_count": cp.get("resume_count", 0) + 1})
            return cp, "approve"

    def mark(self, run_id: str, status: str, **patch: Any) -> dict[str, Any]:
        """在恢复过程中推进状态；用于两阶段提交与最终落 COMPLETED。"""
        with self._lock, _FileLock(self._lock_file(run_id)):
            cp = self._read(run_id)
            if cp is None:
                raise CheckpointNotFound(f"没有找到 run_id={run_id} 的审批断点")
            return self._write({**cp, **patch, "status": status})

    def pending(self) -> list[dict[str, Any]]:
        """列出所有等待人工审批的断点，供审批台使用。"""
        with self._lock:
            out = []
            for path in sorted(self.dir.glob("*.json")):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if record.get("status") == WAITING:
                    out.append(record)
            return out

    @staticmethod
    def summary(record: dict[str, Any]) -> dict[str, Any]:
        """给 HTTP 接口用的精简视图，不把完整 messages 暴露出去。"""
        call = record.get("pending_call") or {}
        result = record.get("result") or {}
        return {
            "run_id": record.get("run_id"),
            "status": record.get("status"),
            "impl": record.get("impl"),
            "question": record.get("question"),
            "pending_tool": {"id": call.get("id"), "name": call.get("name"),
                             "args": call.get("args")} if call else None,
            "counters": record.get("counters"),
            "decision": record.get("decision"),
            "resume_count": record.get("resume_count", 0),
            "reclaim_count": record.get("reclaim_count", 0),
            "created_at": record.get("created_at"),
            "updated_at": record.get("updated_at"),
            "answer": result.get("answer"),
        }

    def _lease_expired(self, cp: dict[str, Any]) -> bool:
        if self.lease_seconds <= 0:
            return True
        ts = _parse_ts(cp.get("updated_at"))
        # 时间戳缺失/损坏时交由人工 force 处理，避免断点永久卡死。
        return ts is None or (time.time() - ts) >= self.lease_seconds
