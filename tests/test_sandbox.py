"""关卡 6 工具沙箱测试：路径白名单、审批前零副作用、子进程隔离。"""
from __future__ import annotations

import dataclasses
import json
import subprocess
import sys

import pytest

from agent import sandbox, tool_args, tools as tools_mod
from agent.config import settings
from agent.guardrails import GuardrailViolation
from agent.sandbox import SandboxViolation
from agent.tools import TOOL_SCHEMAS, ToolExecutor
from agent.trace import Trace


@pytest.fixture
def executor(tmp_path):
    return ToolExecutor(output_dir=tmp_path / "charts")


def _trace(tmp_path) -> Trace:
    return Trace(path=str(tmp_path / "t.jsonl"))


def _enable_run_python(monkeypatch):
    enabled = dataclasses.replace(settings, enable_run_python=True)
    monkeypatch.setattr(tool_args, "settings", enabled)
    monkeypatch.setattr(tools_mod, "settings", enabled)
    monkeypatch.setattr(sandbox, "settings", enabled)
    return enabled


@pytest.mark.parametrize("path", [
    "/etc/passwd",
    "C:\\Windows\\system.ini",
    "//server/share/chart.json",
])
def test_absolute_paths_rejected(executor, tmp_path, path):
    with pytest.raises(SandboxViolation):
        executor.execute("save_chart", {"path": path, "spec": {}},
                         trace=_trace(tmp_path), approved=True)
    assert not (tmp_path / "etc").exists()


@pytest.mark.parametrize("path", [
    "sub/../../escape.json",
    "..\\escape.json",
    "a/./../escape.svg",
])
def test_path_traversal_rejected(executor, tmp_path, path):
    with pytest.raises(SandboxViolation):
        executor.execute("save_chart", {"path": path, "spec": {}},
                         trace=_trace(tmp_path), approved=True)
    assert not (tmp_path / "escape.json").exists()
    assert not (tmp_path / "escape.svg").exists()


def test_symlink_escape_rejected(executor, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("secret", encoding="utf-8")
    base = tmp_path / "charts"
    base.mkdir()
    try:
        (base / "link").symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")

    with pytest.raises(SandboxViolation):
        executor.execute("save_chart", {"path": "link/outside.json", "spec": {}},
                         trace=_trace(tmp_path), approved=True)
    assert outside.read_text(encoding="utf-8") == "secret"


def test_write_requires_approval_and_has_no_side_effect(executor, tmp_path):
    result = executor.execute("save_chart", {"path": "region.json", "spec": {}},
                              trace=_trace(tmp_path))
    assert result["status"] == "NEEDS_APPROVAL"
    assert not (tmp_path / "charts" / "region.json").exists()


def test_invalid_svg_spec_rejected_before_approval(executor, tmp_path):
    bad_spec = {
        "title": "各区域销售额汇总",
        "type": "bar",
        "data": {"labels": ["华东"], "datasets": [{"label": "销售额", "data": [1]}]},
    }
    with pytest.raises(SandboxViolation, match="labels / values"):
        executor.execute("save_chart", {"path": "region.svg", "spec": bad_spec},
                         trace=_trace(tmp_path))
    assert not (tmp_path / "charts" / "region.svg").exists()

    spans = [json.loads(line) for line in (tmp_path / "t.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(s["span"] == "sandbox_violation" for s in spans)
    assert not any(s["span"] == "approval_required" for s in spans), \
        "非法 spec 不能先拿到一次人工审批"


def test_valid_svg_spec_needs_only_one_approval(executor, tmp_path):
    spec = {"title": "区域销售额", "labels": ["华东"], "values": [320000]}
    args = {"path": "region.svg", "spec": spec}
    trace = _trace(tmp_path)
    assert executor.execute("save_chart", args, trace=trace)["status"] == "NEEDS_APPROVAL"
    result = executor.execute("save_chart", args, trace=trace, approved=True,
                              idempotency_key="svg-1")
    assert result["status"] == "OK"
    assert (tmp_path / "charts" / "region.svg").exists()


def test_writes_json_after_approval(executor, tmp_path):
    spec = {"title": "区域汇总", "labels": ["华东"], "values": [320000]}
    result = executor.execute("save_chart", {"path": "region.json", "spec": spec},
                              trace=_trace(tmp_path), approved=True,
                              idempotency_key="chart-1")
    assert result["status"] == "OK"
    assert result["written"] == "region.json"
    written = tmp_path / "charts" / "region.json"
    assert json.loads(written.read_text(encoding="utf-8")) == spec
    assert result["sandbox"] == "path_whitelist"


def test_svg_output_escapes_model_text(executor, tmp_path):
    spec = {"title": "<script>alert(1)</script>", "labels": ["<img>", "正常"], "values": [3, 6]}
    result = executor.execute("save_chart", {"path": "region.svg", "spec": spec},
                              trace=_trace(tmp_path), approved=True)
    assert result["status"] == "OK"
    content = (tmp_path / "charts" / "region.svg").read_text(encoding="utf-8")
    assert content.startswith("<svg")
    assert "<script>" not in content and "<img>" not in content
    assert "&lt;script&gt;" in content


def test_disallowed_extension_rejected(executor, tmp_path):
    with pytest.raises(SandboxViolation):
        executor.execute("save_chart", {"path": "region.png", "spec": {}},
                         trace=_trace(tmp_path), approved=True)


def test_sandbox_violation_written_to_trace(executor, tmp_path):
    trace = _trace(tmp_path)
    with pytest.raises(SandboxViolation):
        executor.execute("save_chart", {"path": "../x.json", "spec": {}},
                         trace=trace, approved=True)
    spans = [json.loads(line) for line in (tmp_path / "t.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(s["span"] == "sandbox_violation" for s in spans)
    assert issubclass(SandboxViolation, GuardrailViolation)


def test_approved_write_is_idempotent(executor, tmp_path):
    args = {"path": "region.json", "spec": {"title": "x"}}
    trace = _trace(tmp_path)
    executor.execute("save_chart", args, trace=trace, approved=True, idempotency_key="k")
    again = executor.execute("save_chart", args, trace=trace, approved=True, idempotency_key="k")
    assert again["cached"] is True


def test_run_python_disabled_by_default(executor, tmp_path):
    assert "run_python" not in {s["name"] for s in TOOL_SCHEMAS}
    with pytest.raises(GuardrailViolation):
        executor.execute("run_python", {"code": "print(1)"},
                         trace=_trace(tmp_path), approved=True)


def test_run_python_requires_approval_and_uses_subprocess(monkeypatch, executor, tmp_path):
    _enable_run_python(monkeypatch)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    trace = _trace(tmp_path)
    args = {"code": "print('ok')"}
    assert executor.execute("run_python", args, trace=trace)["status"] == "NEEDS_APPROVAL"
    assert calls == []

    result = executor.execute("run_python", args, trace=trace, approved=True,
                              idempotency_key="py-1")
    assert result["status"] == "OK" and result["stdout"] == "ok\n"
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[:2] == [sys.executable, "-I"] and cmd[-1] == "print('ok')"
    assert kwargs["capture_output"] is True
    assert kwargs["timeout"] <= settings.python_timeout_s
    assert kwargs["env"] and all("API_KEY" not in k for k in kwargs["env"])


def test_run_python_timeout(monkeypatch, executor, tmp_path):
    _enable_run_python(monkeypatch)

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    result = executor.execute("run_python", {"code": "while True: pass"},
                              trace=_trace(tmp_path), approved=True)
    assert result["status"] == "ERROR" and "超时" in result["error"]


def test_run_python_real_process_has_no_api_key(monkeypatch, executor, tmp_path):
    _enable_run_python(monkeypatch)
    code = "import os; print('LLM_API_KEY' in os.environ)"
    result = executor.execute("run_python", {"code": code},
                              trace=_trace(tmp_path), approved=True)
    assert result["status"] == "OK"
    assert result["stdout"].strip() == "False"
