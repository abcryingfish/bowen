from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd

from .config import SIGNAL_COLUMNS

SIGNAL_ROOT = Path("outputs/sector_peak_valley_ml/stage_ax_daily_signal/sector_probability_history_15")
MARKET_ROOT = Path(r"D:/database/index_data_daily")
OUTPUT_ROOT = Path("outputs/sector_peak_valley_ml/rl_bandit_v1")

BASE_SIGNAL_COLUMNS = tuple(
    f"{horizon}_prob_{side}"
    for horizon in ("ultra_short", "5d", "20d")
    for side in ("valley_bullish", "peak_bearish")
)


def _read_partitioned(root: Path, columns: list[str]) -> pd.DataFrame:
    files = sorted(root.glob("year=*/month=*/merged.parquet"))
    if not files:
        raise FileNotFoundError(f"没有找到分区文件: {root}")
    frames = [pd.read_parquet(path, columns=columns) for path in files]
    frame = pd.concat(frames, ignore_index=True)
    frame["time"] = pd.to_datetime(frame["time"], errors="coerce").dt.floor("D")
    frame["htsc_code"] = frame["htsc_code"].astype(str).str.strip().str.upper()
    return frame.dropna(subset=["htsc_code", "time"]).drop_duplicates(["htsc_code", "time"])


def build_dataset(
    *,
    signal_root: Path = SIGNAL_ROOT,
    market_root: Path = MARKET_ROOT,
    output_path: Path | None = OUTPUT_ROOT / "bandit_dataset.parquet",
    stable_codes: set[str] | None = None,
) -> pd.DataFrame:
    """合并三日概率、板块OHLCV和T+1开盘到收盘收益。"""
    signal_cols = ["htsc_code", "time", *BASE_SIGNAL_COLUMNS]
    signals = _read_partitioned(signal_root, signal_cols)
    signals = signals.loc[signals["htsc_code"].str.startswith("881")].copy()
    if stable_codes is None:
        stable_codes = set(signals["htsc_code"].value_counts().loc[lambda s: s >= 500].index)
    if not stable_codes:
        raise ValueError("没有找到满足覆盖要求的881稳定板块")
    signals = signals.loc[signals["htsc_code"].isin(stable_codes)].copy()
    signals = signals.sort_values(["htsc_code", "time"])
    for col in BASE_SIGNAL_COLUMNS:
        signals[col] = pd.to_numeric(signals[col], errors="coerce")
    signals = signals.rename(columns={col: f"{col}_t" for col in BASE_SIGNAL_COLUMNS})
    for lag in (1, 2):
        lagged = signals[["htsc_code", "time", *[f"{col}_t" for col in BASE_SIGNAL_COLUMNS]]].copy()
        lagged["time"] = lagged.groupby("htsc_code")["time"].shift(-lag)
        lagged = lagged.rename(columns={f"{col}_t": f"{col}_t_{lag}" for col in BASE_SIGNAL_COLUMNS})
        signals = signals.merge(lagged[["htsc_code", "time", *[f"{c}_t_{lag}" for c in BASE_SIGNAL_COLUMNS]]], on=["htsc_code", "time"], how="left")
    market = _read_partitioned(market_root, ["htsc_code", "time", "open", "close", "high", "low", "volume", "value"])
    market = market.loc[market["htsc_code"].isin(stable_codes)].copy()
    market = market.sort_values(["htsc_code", "time"])
    market["next_open"] = market.groupby("htsc_code")["open"].shift(-1)
    market["next_close"] = market.groupby("htsc_code")["close"].shift(-1)
    # T日收盘生成信号并按T日收盘成交，奖励对应T日收盘至T+1收盘。
    market["next_close_return"] = market.groupby("htsc_code")["close"].shift(-1) / market["close"] - 1.0
    market["current_return_1d"] = market["close"] / market.groupby("htsc_code")["close"].shift(1) - 1.0
    frame = signals.merge(market, on=["htsc_code", "time"], how="inner", validate="one_to_one")
    frame["sector_family"] = "881"
    frame = frame.replace([np.inf, -np.inf], np.nan).dropna(subset=["next_close_return", *SIGNAL_COLUMNS])
    frame = frame.sort_values(["time", "htsc_code"]).reset_index(drop=True)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(output_path, index=False)
    return frame
