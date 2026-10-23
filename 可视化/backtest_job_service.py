from __future__ import annotations

import contextlib
import io
import json
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VIS_DIR = Path(__file__).resolve().parent
BACKTRADER_DIR = PROJECT_ROOT / "backtrader"
if str(VIS_DIR) not in sys.path:
    sys.path.insert(0, str(VIS_DIR))
if str(BACKTRADER_DIR) not in sys.path:
    sys.path.append(str(BACKTRADER_DIR))

from configurable_backtest import run_configured_backtest  # noqa: E402
from run_name_format import apply_frontend_run_name_format  # noqa: E402
from market_data_service import invalidate_backtest_history_paths_cache  # noqa: E402


MAX_BACKTEST_WORKERS = 1
LOG_TAIL_LIMIT = 200
_executor = ThreadPoolExecutor(max_workers=MAX_BACKTEST_WORKERS)
_jobs_lock = threading.Lock()
_jobs: dict[str, "BacktestJob"] = {}
# Optuna 寻优：job_id -> cancel Event（仅此类任务可中断）
_study_cancel_events: dict[str, threading.Event] = {}


@dataclass
class BacktestJob:
    job_id: str
    status: str = "queued"
    stage: str = "排队中"
    progress: int = 0
    message: str = ""
    run_tag: str = ""
    run_mode: str = "normal"
    result: dict[str, Any] | None = None
    error: str = ""
    created_at: int = field(default_factory=lambda: int(time.time()))
    updated_at: int = field(default_factory=lambda: int(time.time()))
    log_tail: list[str] = field(default_factory=list)
    started_at: float | None = None
    finished_at: float | None = None
    current_date: str = ""
    date_stage: str = ""
    processed_bars: int = 0
    total_bars: int = 0
    loaded_feeds: int = 0
    total_feeds: int = 0
    stage_timings: list[dict[str, Any]] = field(default_factory=list)
    _created_mono: float = field(default_factory=time.monotonic, repr=False)
    _started_mono: float | None = field(default=None, repr=False)
    _finished_mono: float | None = field(default=None, repr=False)
    _stage_started_mono: float | None = field(default=None, repr=False)

    def append_log(self, text: str) -> None:
        for line in str(text or "").splitlines():
            line = line.strip()
            if line:
                self.log_tail.append(line)
        if len(self.log_tail) > LOG_TAIL_LIMIT:
            self.log_tail = self.log_tail[-LOG_TAIL_LIMIT:]
        self.updated_at = int(time.time())

    def snapshot(self) -> dict[str, Any]:
        result = self.result or {}
        saved_paths = result.get("saved_paths", {}) if isinstance(result, dict) else {}
        now = self._finished_mono if self._finished_mono is not None else time.monotonic()
        current_seconds = max(0.0, now - self._stage_started_mono) if self._stage_started_mono is not None else 0.0
        timings = [dict(row) for row in self.stage_timings]
        if self._stage_started_mono is not None:
            timings.append({"stage": self.stage, "elapsed_seconds": round(current_seconds, 3), "status": "running"})
        return {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "message": self.message,
            "run_tag": self.run_tag,
            "run_mode": self.run_mode,
            "summary_path": saved_paths.get("summary", ""),
            "saved_paths": saved_paths,
            "curve_info": result.get("curve_info", {}) if isinstance(result, dict) else {},
            "summary": result.get("summary", {}) if isinstance(result, dict) else {},
            "study": result.get("study") if isinstance(result, dict) else {},
            "error": self.error,
            "log_tail": list(self.log_tail[-80:]),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": round(max(0.0, now - self._started_mono), 3) if self._started_mono is not None else 0.0,
            "queue_seconds": round(max(0.0, (self._started_mono if self._started_mono is not None else now) - self._created_mono), 3),
            "total_elapsed_seconds": round(max(0.0, now - self._created_mono), 3),
            "current_stage_seconds": round(current_seconds, 3),
            "stage_timings": timings,
            "current_date": self.current_date,
            "date_stage": self.date_stage,
            "processed_bars": self.processed_bars,
            "total_bars": self.total_bars,
            "loaded_feeds": self.loaded_feeds,
            "total_feeds": self.total_feeds,
        }


class _JobLogWriter(io.TextIOBase):
    def __init__(self, job: BacktestJob) -> None:
        self.job = job
        self._buffer = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            with _jobs_lock:
                self.job.append_log(line)
        return len(text)

    def flush(self) -> None:
        if self._buffer:
            with _jobs_lock:
                self.job.append_log(self._buffer)
            self._buffer = ""


def _set_job_state(job: BacktestJob, **updates: Any) -> None:
    with _jobs_lock:
        now = time.monotonic()
        status = updates.get("status", job.status)
        stage = updates.get("stage", job.stage)
        terminal = status in ("done", "failed", "cancelled")
        if status == "running" and job._started_mono is None:
            job._started_mono = now
            job.started_at = time.time()
        if (stage != job.stage or terminal) and job._stage_started_mono is not None:
            job.stage_timings.append({
                "stage": job.stage, "elapsed_seconds": round(max(0.0, now - job._stage_started_mono), 3),
                "status": status if terminal and status != "done" else "completed",
            })
            job._stage_started_mono = None
        if status == "running" and job._stage_started_mono is None:
            job._stage_started_mono = now
        if terminal and job._finished_mono is None:
            job._finished_mono = now
            job.finished_at = time.time()
        if stage != job.stage:
            job.loaded_feeds = job.total_feeds = 0
        if "current_date" in updates:
            job.date_stage = stage
        if "progress" in updates and job.run_mode == "normal":
            updates["progress"] = max(job.progress, updates["progress"])
        for key, value in updates.items():
            setattr(job, key, value)
        job.updated_at = int(time.time())


def _make_progress_callback(job: BacktestJob):
    def with_details(stage: str, progress: int, message: str, **details: Any) -> None:
        allowed = {k: v for k, v in details.items() if k in {
            "current_date", "processed_bars", "total_bars", "loaded_feeds", "total_feeds"}}
        _set_job_state(
            job,
            status="running",
            stage=stage,
            progress=max(0, min(100, int(progress))),
            message=message,
            **allowed,
        )
        with _jobs_lock:
            job.append_log(f"{stage}: {message}")

    def progress_callback(stage: str, progress: int, message: str) -> None:
        with_details(stage, progress, message)

    progress_callback.with_details = with_details
    return progress_callback


def _persist_runtime(job: BacktestJob) -> None:
    """独立诊断文件不覆盖策略指标；失败时仍保留成功的回测结果。"""
    try:
        with _jobs_lock:
            result = job.result or {}
            saved = result.get("saved_paths", {})
            if not saved.get("summary"):
                return
            snapshot = job.snapshot()
            keys = ("job_id", "run_tag", "status", "started_at", "finished_at",
                "elapsed_seconds", "queue_seconds", "total_elapsed_seconds",
                "current_date", "date_stage", "processed_bars", "total_bars", "stage_timings")
            diagnostic = {key: snapshot[key] for key in keys}
            diagnostic["feed_optimization"] = "column_array_cache_and_grouped_stock_frames_v1"
            path = Path(saved["summary"]).with_name(f"runtime_{job.run_tag}.json")
            path.write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding="utf-8")
            saved["runtime"] = str(path)
    except Exception as exc:
        with _jobs_lock:
            job.append_log(f"运行诊断保存失败（回测结果已保留）: {exc}")


def _run_job(job: BacktestJob, payload: dict[str, Any]) -> None:
    progress_callback = _make_progress_callback(job)
    writer = _JobLogWriter(job)
    _set_job_state(job, status="running", stage="启动中", progress=1, message="后台任务已启动")
    try:
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            result = run_configured_backtest(payload, progress_callback=progress_callback)
        writer.flush()
        run_tag = str(result.get("run_tag") or "")
        invalidate_backtest_history_paths_cache()
        _set_job_state(
            job,
            status="done",
            stage="完成",
            progress=100,
            message="回测完成",
            run_tag=run_tag,
            result=result,
        )
        with _jobs_lock:
            job.append_log(f"完成: run_tag={run_tag}")
        _persist_runtime(job)
    except Exception as exc:  # noqa: BLE001
        writer.flush()
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        _set_job_state(
            job,
            status="failed",
            stage="失败",
            progress=100,
            message=detail,
            error=detail,
        )
        with _jobs_lock:
            job.append_log("失败:")
            job.append_log(traceback.format_exc())


def _run_optuna_job(job: BacktestJob, payload: dict[str, Any], cancel_event: threading.Event) -> None:
    adopt = str(payload.get("adopt_model") or "").strip()

    progress_callback = _make_progress_callback(job)

    def log_append(text: str) -> None:
        with _jobs_lock:
            job.append_log(text)

    writer = _JobLogWriter(job)
    _set_job_state(job, status="running", stage="Optuna", progress=1, message="参数寻优已启动")
    try:
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            from optuna_signal_study import run_optuna_signal_study

            result = run_optuna_signal_study(
                payload,
                job_id=job.job_id,
                cancel_event=cancel_event,
                progress_callback=progress_callback,
                log_append=log_append,
            )
        writer.flush()
        run_tag = str(result.get("run_tag") or "")
        study_meta = result.get("study") if isinstance(result.get("study"), dict) else {}
        cancelled = bool(study_meta.get("cancelled"))
        invalidate_backtest_history_paths_cache()
        _set_job_state(
            job,
            status="cancelled" if cancelled else "done",
            stage="已终止" if cancelled else "完成",
            progress=100,
            message="寻优已终止，已完成部分已保存" if cancelled else "参数寻优完成",
            run_tag=run_tag,
            result=result,
        )
        with _jobs_lock:
            job.append_log(f"结束: run_tag={run_tag}, cancelled={cancelled}")
        _persist_runtime(job)
    except Exception as exc:  # noqa: BLE001
        writer.flush()
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        _set_job_state(
            job,
            status="failed",
            stage="失败",
            progress=100,
            message=detail,
            error=detail,
        )
        with _jobs_lock:
            job.append_log("失败:")
            job.append_log(traceback.format_exc())
    finally:
        with _jobs_lock:
            _study_cancel_events.pop(job.job_id, None)


def _prepare_optuna_payload(payload: dict[str, Any], adopt_model: str) -> dict[str, Any]:
    """Optuna 自行拼 run_name 日期前缀；保留用户输入的未加前缀名称。"""
    out = dict(payload)
    raw = str(out.get("run_name_base") or out.get("run_name") or "").strip()
    if not raw:
        raw = "可配置"
    out["run_name_user_base"] = raw
    out.pop("run_name_base", None)
    out.pop("apply_run_name_date_prefix", None)
    return out


def create_backtest_job(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")
    run_mode = str(payload.get("run_mode") or "normal").strip().lower()
    adopt = str(payload.get("adopt_model") or "").strip()
    if run_mode == "optuna":
        if adopt != "configurable_signal_rules":
            raise ValueError("run_mode=optuna 仅支持 adopt_model=configurable_signal_rules")
        if adopt in (
            "zxw_factor_check_only",
            "zxw_factor_check_profit_threshold_dual_assumption",
            "zxw_factor_check_base_threshold",
        ):
            raise ValueError(f"因子检验模型 {adopt} 不支持 run_mode=optuna")
        payload = _prepare_optuna_payload(payload, adopt)
    else:
        payload = apply_frontend_run_name_format(payload)

    job = BacktestJob(job_id=uuid.uuid4().hex[:12], run_mode=run_mode)
    with _jobs_lock:
        _jobs[job.job_id] = job
        job.append_log("任务已创建，等待执行")
    if run_mode == "optuna":
        ev = threading.Event()
        with _jobs_lock:
            _study_cancel_events[job.job_id] = ev
        _executor.submit(_run_optuna_job, job, payload, ev)
    else:
        _executor.submit(_run_job, job, payload)
    return job.snapshot()


def cancel_backtest_job(job_id: Any) -> dict[str, Any]:
    parsed_id = str(job_id or "").strip()
    if not parsed_id:
        raise ValueError("job id 不能为空")
    ev = _study_cancel_events.get(parsed_id)
    if ev is not None:
        ev.set()
        return {"ok": True, "job_id": parsed_id, "message": "已请求终止寻优（当前 trial 结束后不再启动新 trial）"}
    with _jobs_lock:
        if parsed_id not in _jobs:
            raise KeyError(parsed_id)
    return {"ok": False, "job_id": parsed_id, "message": "该任务不支持终止（仅运行中的 Optuna 寻优可终止）"}


def get_backtest_job(job_id: Any) -> dict[str, Any]:
    parsed_id = str(job_id or "").strip()
    if not parsed_id:
        raise ValueError("job id 不能为空")
    with _jobs_lock:
        job = _jobs.get(parsed_id)
        if job is None:
            raise KeyError(parsed_id)
        return job.snapshot()
