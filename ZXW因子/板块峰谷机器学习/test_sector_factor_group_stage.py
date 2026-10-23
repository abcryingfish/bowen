"""板块六组因子构建器的确定性测试。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


_MODULE_PATH = Path(__file__).with_name("sector_factor_group_stage.py")
_SPEC = importlib.util.spec_from_file_location("sector_factor_group_stage", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)


def _relative_panel() -> pd.DataFrame:
    dates = pd.date_range("2020-01-01", periods=70)
    rows = []
    for family, code, multiplier in (
        ("881", "881001.THS", 1.0),
        ("881", "881002.THS", 2.0),
        ("885", "885001.THS", 3.0),
    ):
        for index, time in enumerate(dates):
            base = index / 1000.0
            rows.append(
                {
                    "htsc_code": code,
                    "time": time,
                    "sector_family": family,
                    "mkt_return_1d": multiplier * (0.0005 + index * 0.00001),
                    "mkt_momentum_5d": multiplier * base,
                    "mkt_momentum_20d": multiplier * base,
                    "mkt_momentum_60d": multiplier * base,
                }
            )
    return pd.DataFrame(rows)


def test_relative_strength_is_cross_sectional_and_causal() -> None:
    result = _MODULE.build_relative_strength(_relative_panel())
    date = result["time"].max()
    latest = result[result["time"] == date].set_index("htsc_code")
    assert latest.loc["885001.THS", "strength_pct_all_20d"] == 1.0
    assert latest.loc["881001.THS", "rs_vs_family_20d"] < 0
    assert latest.loc["881002.THS", "rs_vs_family_20d"] > 0
    assert np.isfinite(latest["residual_strength_20d"]).all()


def test_hot_streak_resets_after_no_hot_stock() -> None:
    frame = pd.DataFrame(
        {
            "htsc_code": ["881001.THS"] * 5,
            "time": pd.date_range("2020-01-01", periods=5),
            "hot_stock_ratio_top100": [0.1, 0.2, 0.0, np.nan, 0.3],
        }
    )
    result = _MODULE.add_hot_streak(frame)
    assert result["hot_streak_days"].tolist() == [1, 2, 0, 0, 1]


def test_hot_rank_one_gets_highest_popularity_strength() -> None:
    ranks = pd.Series([1.0, 2.0, 10.0, np.nan])
    result = _MODULE.popularity_strength_from_rank(ranks)
    assert result.iloc[0] == 1.0
    assert result.iloc[1] > result.iloc[2]
    assert pd.isna(result.iloc[3])


def test_group_validation_reports_coverage() -> None:
    frame = pd.DataFrame(
        {
            "htsc_code": ["881001.THS", "881002.THS"],
            "time": pd.to_datetime(["2020-01-01", "2020-01-01"]),
            "factor": [1.0, np.nan],
        }
    )
    result = _MODULE.validate_group(frame, "demo", ["factor"])
    assert result["rows"] == 2
    assert result["valid_rows"] == 1
    assert result["coverage"] == 0.5


def _constituent_fixture(tmp_path, bad=None):
    dates = pd.date_range("2026-01-01", periods=35)
    stocks = pd.DataFrame([
        {"htsc_code": code, "time": date, "close": 50. if code == "000002.SZ" and i >= 25 else 100.,
         "high": 50. if code == "000002.SZ" and i >= 25 else 100.,
         "low": 50. if code == "000002.SZ" and i >= 25 else 100., "value": 1000.}
        for code in ("000001.SZ", "000002.SZ") for i, date in enumerate(dates)])
    adjustment = pd.DataFrame({"htsc_code": ["000002.SZ"] * 35, "time": dates,
                               "adj_factor": [1.] * 25 + [2.] * 10})
    if bad == "missing": adjustment = adjustment.iloc[:-1]
    if bad == "zero": adjustment.loc[34, "adj_factor"] = 0.
    if bad == "infinite": adjustment.loc[34, "adj_factor"] = np.inf
    if bad == "duplicate": adjustment = pd.concat([adjustment, adjustment.iloc[-1:]])
    for name, frame in (("stock", stocks), ("adj", adjustment),
                        ("events", pd.DataFrame({"htsc_code": ["000002.SZ"], "event_date": pd.to_datetime(["2025-12-31"])}))):
        path = tmp_path / name / "year=2026/month=01/merged.parquet"
        path.parent.mkdir(parents=True)
        frame.to_parquet(path, index=False)
    panel = pd.DataFrame({"htsc_code": ["881001.THS"] * 35, "time": dates, "sector_family": ["881"] * 35})
    members = pd.DataFrame({"sector_code": ["881001.THS"] * 2, "stock_code": ["000001.SZ", "000002.SZ"]})
    return panel, members


def test_no_event_member_is_kept_and_split_adjusted_only_once(tmp_path):
    panel, members = _constituent_fixture(tmp_path)
    breadth, leader = _MODULE.build_constituent_groups(panel, members, tmp_path / "stock", tmp_path / "adj", tmp_path / "events")
    assert breadth.iloc[-1].constituent_valid_count == 2
    assert breadth.iloc[-1].constituent_coverage == 1.
    assert breadth.constituent_up_ratio_1d.iloc[1:].eq(0.).all()
    assert breadth.constituent_down_ratio_1d.iloc[1:].eq(0.).all()
    assert breadth.attrs["adjustment_audit"]["no_event_member_observations"] == 35


@pytest.mark.parametrize("bad", ["missing", "zero", "infinite", "duplicate"])
def test_event_stock_bad_adjustment_stops_aggregation(tmp_path, bad):
    panel, members = _constituent_fixture(tmp_path, bad)
    with pytest.raises(Exception, match="成分股复权异常"):
        _MODULE.build_constituent_groups(panel, members, tmp_path / "stock", tmp_path / "adj", tmp_path / "events")


def test_missing_event_source_cannot_be_interpreted_as_no_events(tmp_path):
    with pytest.raises(FileNotFoundError, match="无法确认无事件"):
        _MODULE.load_adjustment_event_codes(tmp_path / "missing")


def test_prices_before_first_effective_event_need_no_adjustment_row(tmp_path):
    panel, members = _constituent_fixture(tmp_path)
    path = tmp_path / "adj/year=2026/month=01/merged.parquet"
    adjustment = pd.read_parquet(path).iloc[25:]
    adjustment.to_parquet(path, index=False)
    pd.DataFrame({"htsc_code": ["000002.SZ"], "event_date": pd.to_datetime(["2026-01-25"])}).to_parquet(
        tmp_path / "events/year=2026/month=01/merged.parquet", index=False)
    breadth, _ = _MODULE.build_constituent_groups(panel, members, tmp_path / "stock", tmp_path / "adj", tmp_path / "events")
    assert breadth.constituent_valid_count.iloc[1:].eq(2).all()
    assert breadth.constituent_up_ratio_1d.iloc[1:].eq(0.).all()
    assert breadth.constituent_down_ratio_1d.iloc[1:].eq(0.).all()
