"""工具沙箱（关卡 6）。

两层隔离：
1. save_chart：路径白名单 + 后缀白名单 + resolve 后二次校验，杜绝 ../ 穿越与符号链接逃逸；
2. run_python：默认关闭，启用后也只在独立子进程执行，带超时、最小环境变量与
   POSIX 下的 CPU / 内存 / 文件大小限制，绝不在主进程 exec。

面试要点：这是「最小权限 + 工具权限分级」的教学级实现。
Windows 没有 RLIMIT，进程组 + 超时只能兜底，真正隔离要靠容器 / Job Object；
面试时应如实讲清这个边界，不要把它说成生产级沙箱。
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import settings
from .guardrails import GuardrailViolation
from .tool_args import SvgChartSpec

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_SUFFIXES = {".json", ".svg"}
MAX_SPEC_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 8000
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


class SandboxViolation(GuardrailViolation):
    """沙箱拒绝。继承 GuardrailViolation，便于作为 observation 回灌给模型。"""


def output_base(output_dir: str | Path | None = None) -> Path:
    """允许写入的根目录，相对路径按项目根解析。"""
    raw = Path(output_dir or settings.chart_output_dir)
    return (raw if raw.is_absolute() else ROOT / raw).resolve()


def resolve_whitelisted_path(raw_path: str, output_dir: str | Path | None = None) -> Path:
    """把模型给的路径限制在白名单目录内；任何越界都抛 SandboxViolation。"""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SandboxViolation("路径不能为空")
    path = raw_path.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise SandboxViolation("路径包含非法控制字符")

    normalized = path.replace("\\", "/")
    if normalized.startswith("/") or _WINDOWS_DRIVE.match(normalized):
        raise SandboxViolation("只允许白名单目录内的相对路径")
    parts = normalized.split("/")
    if ".." in parts:
        raise SandboxViolation("不允许路径穿越（..）")

    suffix = Path(normalized).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise SandboxViolation(f"不允许的文件类型：{suffix or '无后缀'}")

    base = output_base(output_dir)
    target = (base / normalized).resolve()  # resolve 会展开已存在的符号链接
    try:
        inside = os.path.commonpath([str(base), str(target)]) == str(base)
    except ValueError:  # 不同盘符
        inside = False
    if not inside:
        raise SandboxViolation("路径超出允许目录（符号链接或越界）")
    return target


def chart_target_suffix(path: object) -> str:
    """只从路径文本取后缀，决定审批前该按哪种 spec 规则校验。"""
    if not isinstance(path, str):
        return ""
    return Path(path.strip().replace("\\", "/")).suffix.lower()


def validate_chart_spec(spec: object, suffix: str) -> None:
    """审批前就能做的 spec 校验；render_chart 执行时会再校验一次。"""
    if not isinstance(spec, dict):
        raise SandboxViolation("spec 必须是对象")
    payload = json.dumps(spec, ensure_ascii=False, sort_keys=True)
    if len(payload.encode("utf-8")) > MAX_SPEC_BYTES:
        raise SandboxViolation(f"spec 超过 {MAX_SPEC_BYTES} 字节上限")
    if suffix == ".json":
        return
    if suffix != ".svg":
        raise SandboxViolation(f"不允许的文件类型：{suffix or '无后缀'}")

    labels = spec.get("labels", [])
    values = spec.get("values", [])
    if (not isinstance(labels, list) or not isinstance(values, list)
            or not labels or len(labels) != len(values)):
        raise SandboxViolation("SVG 渲染需要等长且非空的 labels / values")

    try:
        SvgChartSpec.model_validate(spec)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        raise SandboxViolation(f"SVG spec 不合法：{details}") from exc


def render_chart(spec: dict, suffix: str) -> str:
    """生成落盘内容。SVG 走转义，避免把模型输出当成可执行的标记。"""
    validate_chart_spec(spec, suffix)
    if suffix == ".json":
        return json.dumps(spec, ensure_ascii=False, sort_keys=True) + "\n"

    title = html.escape(str(spec.get("title", "Chart")))
    labels = spec["labels"]
    values = spec["values"]
    numbers: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SandboxViolation("values 必须是数字数组")
        numbers.append(max(float(value), 0.0))

    scale = max(numbers) or 1.0
    width, height, row_h = 420, 40 + 28 * len(numbers), 28
    rows = []
    for i, (label, value) in enumerate(zip(labels, numbers)):
        y = 24 + i * row_h
        bar = round(240 * value / scale, 2)
        rows.append(
            f'<text x="8" y="{y + 12}" font-size="12">{html.escape(str(label))}</text>'
            f'<rect x="140" y="{y}" width="{bar}" height="16" fill="#4c78a8"/>'
            f'<text x="{140 + bar + 6}" y="{y + 12}" font-size="12">{value:g}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
        f'<title>{title}</title>{"".join(rows)}</svg>\n'
    )


def _child_env() -> dict[str, str]:
    """只传最小环境变量，绝不把 LLM_API_KEY 等凭据带进子进程。"""
    if os.name == "nt":
        return {
            "SystemRoot": os.environ.get("SystemRoot", ""),
            "TEMP": os.environ.get("TEMP", ""),
            "TMP": os.environ.get("TMP", ""),
            "PYTHONIOENCODING": "utf-8",
        }
    return {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "PYTHONIOENCODING": "utf-8"}


def run_python_sandboxed(
    code: str,
    *,
    timeout_s: float | None = None,
    cpu_seconds: int | None = None,
    memory_mb: int | None = None,
    output_dir: str | Path | None = None,
) -> dict:
    """在独立进程运行代码，返回结构化结果；任何失败都不抛到 Agent 主循环之外。

    POSIX 用 RLIMIT 限制 CPU / 内存 / 文件大小；Windows 只有超时 + 新进程组，
    强隔离需要容器或 Job Object，见模块 docstring。
    """
    if not isinstance(code, str) or not code.strip():
        raise SandboxViolation("代码不能为空")
    if len(code) > 4000:
        raise SandboxViolation("代码超过 4000 字符上限")

    timeout = float(timeout_s or settings.python_timeout_s)
    timeout = max(0.1, min(timeout, settings.python_timeout_s))
    cwd = output_base(output_dir) / "_python_workdir"
    cwd.mkdir(parents=True, exist_ok=True)

    preexec_fn = None
    if os.name == "posix":
        import resource  # POSIX only

        cpu = int(cpu_seconds or settings.python_cpu_seconds)
        mem = int(memory_mb or settings.python_memory_mb) * 1024 * 1024

        def apply_limits() -> None:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_SPEC_BYTES, MAX_SPEC_BYTES))

        preexec_fn = apply_limits
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_child_env(),
            cwd=str(cwd),
            preexec_fn=preexec_fn,
            creationflags=flags,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "ERROR", "error": f"代码执行超时（{timeout:g}s）", "sandbox": "subprocess"}
    except OSError as exc:
        return {"status": "ERROR", "error": f"子进程启动失败：{exc}", "sandbox": "subprocess"}

    stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
    stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]
    if proc.returncode != 0:
        return {"status": "ERROR", "error": f"退出码 {proc.returncode}：{stderr.strip()[:200]}",
                "sandbox": "subprocess"}
    return {"status": "OK", "stdout": stdout, "stderr": stderr,
            "exit_code": proc.returncode, "sandbox": "subprocess"}
