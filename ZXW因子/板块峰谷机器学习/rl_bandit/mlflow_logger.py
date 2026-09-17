from __future__ import annotations

from pathlib import Path
from typing import Any


def log_run(
    *,
    metrics: dict[str, float],
    params: dict[str, Any],
    artifacts: list[Path] | None = None,
    tracking_db: Path = Path(r"D:/database/sector_peak_valley_ml/models/rl_bandit_mlflow.db"),
    artifact_root: Path = Path(r"D:/database/sector_peak_valley_ml/models/rl_bandit_mlflow_artifacts"),
    experiment: str = "sector_rotation_881_bandit_v1",
) -> str:
    """写入独立MLflow实验；不触碰既有tracking URI。"""
    try:
        import mlflow
    except ImportError as exc:
        raise RuntimeError("训练RL前请在项目虚拟环境安装 mlflow") from exc
    tracking_db.parent.mkdir(parents=True, exist_ok=True)
    artifact_root.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{tracking_db.as_posix()}")
    mlflow.set_experiment(experiment)
    with mlflow.start_run() as run:
        mlflow.log_params({str(k): str(v) for k, v in params.items()})
        mlflow.log_metrics({str(k): float(v) for k, v in metrics.items()})
        for path in artifacts or []:
            if path.exists():
                mlflow.log_artifact(str(path))
        return run.info.run_id
