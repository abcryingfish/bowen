"""同步板块峰谷模型的 MLflow 日期元数据，并登记当前生产推理 Bundle。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import mlflow
from mlflow.tracking import MlflowClient


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODEL_ROOT = Path(r"D:\database\sector_peak_valley_ml\models")
TRACKING_DB = MODEL_ROOT / "mlflow.db"
ARTIFACT_ROOT = MODEL_ROOT / "mlflow_artifacts"
OUTPUT_ROOT = PROJECT_ROOT / "outputs" / "sector_peak_valley_ml" / "stage_ax_daily_signal"
AUDIT_ROOT = PROJECT_ROOT / "outputs" / "sector_peak_valley_ml"
EXPERIMENT = "sector_peak_valley_production_bundle_v1"
REGISTERED_NAME = "sector_peak_valley_production_bundle"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def update_run_dates(client: MlflowClient) -> int:
    updated = 0
    for target, audit_name, experiment_name in (
        ("peak", "stage_g_lgbm_blend_long_peak/blend_audit.json", "sector_peak_valley_lgbm_long_peak_blend_v1"),
        ("valley", "stage_g_lgbm_blend_long_valley/blend_audit.json", "sector_peak_valley_lgbm_long_valley_blend_v1"),
    ):
        audit = load_json(AUDIT_ROOT / audit_name)
        experiment = client.get_experiment_by_name(experiment_name)
        if experiment is None:
            continue
        for fold in audit.get("folds", []):
            run_id = fold.get("run_id")
            if not run_id:
                continue
            values = {
                "train_end": fold.get("train_end", ""),
                "validation_start": fold.get("validation_start", ""),
                "validation_end": fold.get("validation_end", ""),
                "test_start": fold.get("test_start", ""),
                "test_end": fold.get("test_end", ""),
                "target_side": target,
            }
            for key, value in values.items():
                if value:
                    client.log_param(run_id, key, str(value))
            updated += 1
    return updated


def build_manifest() -> Path:
    daily = load_json(OUTPUT_ROOT / "daily_signal_manifest.json")
    paths = daily["model_paths"]
    manifest = {
        "bundle_name": REGISTERED_NAME,
        "bundle_version_policy": "MLflow alias champion",
        "asof_time": daily.get("asof_time"),
        "inference_only": daily.get("training_or_tuning") is False,
        "event_count": daily.get("event_count"),
        "periods": daily.get("periods"),
        "model_paths": paths,
        "model_directories": {
            "core_groups": str(MODEL_ROOT / "core_groups_v1"),
            "market_state_group": str(MODEL_ROOT / "market_state_group_v1"),
            "technical_subgroups": str(MODEL_ROOT / "technical_subgroups_v1"),
            "technical_group": str(MODEL_ROOT / "technical_group_v1"),
            "core_blend": str(MODEL_ROOT / "core_blend_oof_selected_v3"),
            "state_probability": str(MODEL_ROOT / "state_probability_v2_5class"),
        },
        "source_manifest_sha256": sha256(OUTPUT_ROOT / "daily_signal_manifest.json"),
    }
    path = OUTPUT_ROOT / "production_bundle_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def register_bundle(client: MlflowClient, manifest_path: Path) -> dict[str, str]:
    experiment = client.get_experiment_by_name(EXPERIMENT)
    if experiment is None:
        experiment_id = client.create_experiment(EXPERIMENT, artifact_location=ARTIFACT_ROOT.as_uri())
    else:
        experiment_id = experiment.experiment_id
    with mlflow.start_run(experiment_id=experiment_id, run_name="production_bundle_20260908") as run:
        manifest = load_json(manifest_path)
        mlflow.log_params({"asof_time": manifest["asof_time"], "event_count": str(manifest["event_count"]), "inference_only": "true"})
        mlflow.log_artifact(str(manifest_path), artifact_path="bundle")
        run_id = run.info.run_id
    versions = client.search_model_versions(f"name='{REGISTERED_NAME}'")
    existing = [v for v in versions if v.run_id == run_id]
    # MLflow 3 不允许把普通 artifact 目录直接传给 register_model；
    # Bundle 是可追溯清单，因此使用其本地路径创建 Registry 版本。
    version = existing[0] if existing else client.create_model_version(
        name=REGISTERED_NAME, source=str(manifest_path), run_id=run_id
    )
    client.set_registered_model_alias(REGISTERED_NAME, "champion", version.version)
    client.set_registered_model_tag(REGISTERED_NAME, "bundle_role", "production_inference")
    client.set_model_version_tag(REGISTERED_NAME, version.version, "asof_time", manifest["asof_time"])
    client.set_model_version_tag(REGISTERED_NAME, version.version, "inference_only", "true")
    return {"registered_name": REGISTERED_NAME, "version": str(version.version), "alias": "champion", "run_id": run_id}


def main() -> None:
    mlflow.set_tracking_uri(f"sqlite:///{TRACKING_DB.as_posix()}")
    client = MlflowClient()
    count = update_run_dates(client)
    manifest_path = build_manifest()
    result = register_bundle(client, manifest_path)
    print(json.dumps({"updated_runs": count, "manifest": str(manifest_path), **result}, ensure_ascii=False))


if __name__ == "__main__":
    main()
