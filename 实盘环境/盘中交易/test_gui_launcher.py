# -*- coding: utf-8 -*-
"""用无交易能力的子程序验证 Windows 启动器及退出记录。"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows CMD launcher")
LAUNCHER = Path(__file__).resolve().parents[2] / "可视化" / "start_intraday_gui.bat"


def _run_launcher(tmp_path: Path, stub_code: str, *, blocked_log: bool = False):
    stub = tmp_path / "无交易测试.py"
    stub.write_text(stub_code, encoding="utf-8")
    source = LAUNCHER.read_text(encoding="utf-8")
    replacements = {
        '"%~dp0..\\.venv\\Scripts\\python.exe"': f'"{sys.executable}"',
        '"%~dp0..\\实盘环境\\盘中交易\\trade_service.py"': f'"{stub}"',
    }
    for old, new in replacements.items():
        assert source.count(old) == 1
        source = source.replace(old, new)
    source = source.replace("\npause\n", "\nrem pause skipped in test\n")
    test_launcher = tmp_path / "启动 测试.bat"
    test_launcher.write_bytes(source.replace("\n", "\r\n").encode("utf-8"))
    log_dir = tmp_path / "中文 日志"
    if blocked_log:
        log_dir.write_text("file blocks directory creation", encoding="utf-8")
    env = dict(os.environ, TRADE_LOG_DIR=str(log_dir))
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", str(test_launcher)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=30,
    )
    return result, log_dir


@pytest.mark.parametrize("exit_code", [0, 37])
def test_launcher_preserves_output_and_exit_code(tmp_path, exit_code):
    result, log_dir = _run_launcher(tmp_path, (
        "import sys, faulthandler\n"
        "assert faulthandler.is_enabled()\n"
        "print('中文标准输出', flush=True)\n"
        "print('中文错误输出', file=sys.stderr, flush=True)\n"
        f"raise SystemExit({exit_code})\n"
    ))
    assert result.returncode == exit_code, result.stdout + result.stderr
    logs = list(log_dir.glob("gui_8093_*.log"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8")
    assert "[START " in content
    assert "中文标准输出" in content
    assert "中文错误输出" in content
    assert "[EXIT " in content
    assert f"exit_code={exit_code}" in content
    assert "运行日志实时写入" in result.stdout


def test_launcher_preserves_exception_traceback(tmp_path):
    result, log_dir = _run_launcher(tmp_path, "raise RuntimeError('测试异常')\n")
    assert result.returncode == 1
    content = next(log_dir.glob("*.log")).read_text(encoding="utf-8")
    assert "Traceback" in content
    assert "RuntimeError: 测试异常" in content
    assert "exit_code=1" in content


def test_launcher_does_not_start_without_writable_log(tmp_path):
    marker = tmp_path / "should_not_exist"
    result, _ = _run_launcher(tmp_path, (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('started')\n"
    ), blocked_log=True)
    assert result.returncode == 1
    assert "服务未启动" in result.stdout
    assert not marker.exists()


def test_launcher_encoding_and_line_endings():
    data = LAUNCHER.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    data.decode("utf-8")
    assert b"\n" not in data.replace(b"\r\n", b"")
