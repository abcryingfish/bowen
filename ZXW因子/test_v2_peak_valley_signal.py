from __future__ import annotations

import numpy as np
import pandas as pd

from V2信号波峰波谷 import (
    FACTOR_ID,
    build_v2_peak_valley_signal_bundle,
    plan_v2_peak_valley_signal_refresh,
)


def test_bundle_matches_existing_frontend_zigzag_rule() -> None:
    dates = pd.bdate_range("2026-01-01", periods=9)
    close = pd.DataFrame(
        {"000001.SZ": [100.0, 130.0, 120.0, 100.0, 70.0, 75.0, 90.0, 100.0, 110.0]},
        index=dates,
    )

    signal = build_v2_peak_valley_signal_bundle(close)["factor_dfs"][FACTOR_ID]

    assert signal.loc[dates[1], "000001.SZ"] == 1.0
    assert signal.loc[dates[4], "000001.SZ"] == -1.0
    assert signal.loc[dates[8], "000001.SZ"] == 1.0
    assert signal.loc[dates[[0, 2, 3, 5, 6, 7]], "000001.SZ"].eq(0.0).all()


def test_bundle_preserves_missing_bars_and_calculates_each_code_independently() -> None:
    dates = pd.bdate_range("2026-01-01", periods=10)
    close = pd.DataFrame(
        {
            "000001.SZ": [100.0, 106.0, 112.0, np.nan, 100.0, 94.0, 98.0, 100.0, 105.0, 106.0],
            "000002.SZ": [10.0] * 10,
        },
        index=dates,
    )

    signal = build_v2_peak_valley_signal_bundle(close)["factor_dfs"][FACTOR_ID]

    assert np.isnan(signal.loc[dates[3], "000001.SZ"])
    assert signal["000002.SZ"].eq(0.0).all()
    assert set(signal["000001.SZ"].dropna().unique()).issubset({-1.0, 0.0, 1.0})


def test_zero_previous_close_follows_frontend_zero_return_rule() -> None:
    dates = pd.bdate_range("2026-01-01", periods=5)
    close = pd.DataFrame({"000001.SZ": [0.0, 10.0, 12.0, 8.0, 10.0]}, index=dates)

    signal = build_v2_peak_valley_signal_bundle(close)["factor_dfs"][FACTOR_ID]

    assert np.isfinite(signal.to_numpy()).all()


def test_latest_sixty_bars_use_the_frontend_180_day_window() -> None:
    dates = pd.bdate_range("2025-01-01", periods=300)
    prefix = np.where(np.arange(170) % 2 == 0, 50.0, 150.0)
    tail = np.linspace(100.0, 130.0, 130)
    close = pd.DataFrame({"000001.SZ": np.concatenate([prefix, tail])}, index=dates)
    frontend_start = dates[-1] - pd.Timedelta(days=180)
    frontend_close = close.loc[close.index >= frontend_start]

    full_signal = build_v2_peak_valley_signal_bundle(close)["factor_dfs"][FACTOR_ID]
    frontend_signal = build_v2_peak_valley_signal_bundle(frontend_close)["factor_dfs"][FACTOR_ID]

    pd.testing.assert_series_equal(
        full_signal["000001.SZ"].loc[frontend_signal.index[-60:]],
        frontend_signal["000001.SZ"].iloc[-60:],
        check_names=False,
    )


def test_refresh_plan_rewrites_sixty_trading_days() -> None:
    dates = pd.bdate_range("2026-01-01", periods=100)

    plan = plan_v2_peak_valley_signal_refresh(
        dates,
        existing_last_date=dates[90],
        start_date=dates[0],
        end_date=dates[-1],
    )

    assert plan["needs_refresh"] is True
    assert plan["write_start"] == dates[40]


def test_refresh_plan_skips_when_factor_is_current() -> None:
    dates = pd.bdate_range("2026-01-01", periods=20)

    plan = plan_v2_peak_valley_signal_refresh(
        dates,
        existing_last_date=dates[-1],
        start_date=dates[0],
        end_date=dates[-1],
    )

    assert plan == {"needs_refresh": False, "write_start": None}
