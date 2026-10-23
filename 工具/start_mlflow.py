"""从项目根目录启动支持 Windows Assistant 命令执行的 MLflow。"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PYTHON_PATH = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
TRACKING_DB = Path(r"D:\database\sector_peak_valley_ml\models\mlflow.db")
ARTIFACT_ROOT = TRACKING_DB.parent / "mlflow_artifacts"


def main() -> int:
    if not PYTHON_PATH.is_file() or not TRACKING_DB.is_file():
        raise FileNotFoundError("项目虚拟环境或已有 MLflow 数据库不存在，停止启动。")
    env = os.environ.copy()
    env["PATH"] = str(PYTHON_PATH.parent) + os.pathsep + env.get("PATH", "")
    env["VIRTUAL_ENV"] = str(PYTHON_PATH.parent.parent)
    # 本机虚拟环境含系统编码的 .pth；强制 UTF-8 默认文件编码会使 Python
    # 在 site 初始化时失败。只将标准输入输出设为 UTF-8，文件读取显式指定编码。
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    command = [
        str(PYTHON_PATH), "-m", "mlflow", "server",
        "--backend-store-uri", f"sqlite:///{TRACKING_DB.as_posix()}",
        "--default-artifact-root", ARTIFACT_ROOT.as_uri(),
        "--host", "127.0.0.1", "--port", "5000", "--workers", "1",
    ]
    # Windows 的多 worker 模式会使用不支持异步子进程的 SelectorEventLoop。
    # 固定 cwd 和 PATH，使 Assistant 的相对路径与 python 命令落到本项目。
    return subprocess.call(command, cwd=PROJECT_ROOT, env=env)


if __name__ == "__main__":
    sys.exit(main())
