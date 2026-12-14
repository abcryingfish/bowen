"""D33: financial gates must use report versions known at the observation date."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from models.zxw_factor_check_base_threshold import fundamental_filter as ff


def income_frame(rows, code="000001.SZ"):
    return pd.DataFrame(
        [(code, f"{year}-12-31", announced, value) for year, announced, value in rows],
        columns=["htsc_code", "end_date", "announce_date", "revenue"],
    )


def roe_frame(rows, code="000001.SZ"):
    out = income_frame(rows, code).rename(columns={"revenue": "equity_roe"})
    out["net_roe"] = np.nan
    out["du_return_on_equity"] = np.nan
    return out


def latest(frame, day):
    return frame[frame.indicator_asof_date.le(pd.Timestamp(day))].iloc[-1]


def test_future_revision_keeps_original_report_and_prefix_is_invariant():
    income = income_frame([(2024, "2025-03-01", 100), (2025, "2026-03-01", 125),
                           (2025, "2026-08-01", 150)])
    roe = roe_frame([(2025, "2026-03-01", 12), (2025, "2026-08-01", 8)])
    full = ff._build_q4_indicator_frame(income, roe)
    june = latest(full, "2026-06-01")
    assert june.end_date == pd.Timestamp("2025-12-31")
    assert june.roe == 12 and june.oper_revenue_yoy == 25
    assert latest(full, "2026-08-01").oper_revenue_yoy == 50
    for day in ["2025-03-01", "2026-03-01", "2026-06-01", "2026-08-01"]:
        prefix = ff._build_q4_indicator_frame(
            income[income.announce_date.le(day)], roe[roe.announce_date.le(day)]
        )
        pd.testing.assert_frame_equal(
            full[full.indicator_asof_date.le(pd.Timestamp(day))].reset_index(drop=True), prefix
        )


def test_older_revenue_revision_updates_current_dependency_without_rolling_back():
    income = income_frame([(2024, "2025-03-01", 100), (2025, "2026-03-01", 125),
                           (2024, "2026-08-01", 80)])
    result = ff._build_q4_indicator_frame(income, pd.DataFrame())
    before, after = latest(result, "2026-07-31"), latest(result, "2026-08-01")
    assert before.oper_revenue_yoy == 25
    assert after.end_date == pd.Timestamp("2025-12-31")
    assert after.announce_date == pd.Timestamp("2026-03-01")
    assert after.indicator_asof_date == pd.Timestamp("2026-08-01")
    assert after.oper_revenue_yoy == 56.25


def test_roe_dependency_revision_uses_current_five_report_window():
    roe = roe_frame([(y, f"{y+1}-03-01", v) for y, v in
                     [(2020, 5), (2021, 10), (2022, 15), (2023, 20), (2024, 25), (2025, 30)]])
    roe = pd.concat([roe, roe_frame([(2022, "2026-08-01", 5),
                                    (2020, "2026-09-01", 999)])], ignore_index=True)
    result = ff._build_q4_indicator_frame(pd.DataFrame(), roe)
    assert latest(result, "2026-06-01").roe_5y_avg == 20
    assert latest(result, "2026-08-01").roe_5y_avg == 18
    assert latest(result, "2026-09-01").roe_5y_avg == 18
    assert result.end_date.is_monotonic_increasing


@pytest.mark.parametrize("first", ["income", "roe"])
def test_sources_become_known_independently(first):
    income_day, roe_day = ("2026-04-20", "2026-04-21") if first == "income" else ("2026-04-21", "2026-04-20")
    income = income_frame([(2024, "2025-04-01", 100), (2025, income_day, 125)])
    roe = roe_frame([(2024, "2025-04-01", 20), (2025, roe_day, 12)])
    result = ff._build_q4_indicator_frame(income, roe)
    early, later = latest(result, "2026-04-20"), latest(result, "2026-04-21")
    assert pd.isna(early.roe if first == "income" else early.oper_revenue_yoy)
    assert later.roe == 12 and later.oper_revenue_yoy == 25
    valuation = pd.DataFrame({"htsc_code": ["000001.SZ"] * 2,
        "time": ["2026-04-20", "2026-04-21"], "pettm": [20, 20], "pb": [2, 2]})
    probe = valuation[["htsc_code", "time"]].assign(strong_buy_signal=1.0)
    filtered, _ = ff.apply_base_threshold_filter(probe, valuation, result)
    assert pd.isna(filtered.strong_buy_signal.iloc[0])
    assert filtered.strong_buy_signal.iloc[1] == 1


def test_same_day_batch_deduplication_and_stock_isolation():
    a = income_frame([(2025, "2026-04-20", 120), (2024, "2026-04-20", 100),
                      (2025, "2026-04-20", 125)])
    b = income_frame([(2024, "2026-04-20", 200), (2025, "2026-04-20", 210)], code="000002.SZ")
    result = ff._build_q4_indicator_frame(pd.concat([a, b]), pd.DataFrame())
    assert len(result) == 2
    assert result.set_index("htsc_code").oper_revenue_yoy.to_dict() == {"000001.SZ": 25, "000002.SZ": 5}


@pytest.mark.parametrize("previous,current,expected", [(0, 100, None), (100, None, None),
    (None, 100, None), (100, 100, 0), (-100, -50, 50), (100, np.inf, None)])
def test_growth_unknown_real_zero_and_negative_base(previous, current, expected):
    result = ff._build_q4_indicator_frame(income_frame([
        (2024, "2025-04-01", previous), (2025, "2026-04-01", current)]), pd.DataFrame())
    value = result.iloc[-1].oper_revenue_yoy
    assert pd.isna(value) if expected is None else value == expected


def test_roe_unknown_revision_does_not_reuse_old_value_and_zero_is_real():
    roe = roe_frame([(2025, "2026-04-01", 20), (2025, "2026-05-01", None),
                     (2025, "2026-06-01", 0)])
    result = ff._build_q4_indicator_frame(pd.DataFrame(), roe)
    assert pd.isna(latest(result, "2026-05-01").roe)
    assert latest(result, "2026-06-01").roe == 0


def test_roe_null_report_counts_toward_five_report_window():
    roe = roe_frame([(y, f"{y+1}-03-01", v) for y, v in
                     [(2020, 100), (2021, None), (2022, 10), (2023, 20), (2024, 30), (2025, None)]])
    last = ff._build_q4_indicator_frame(pd.DataFrame(), roe).iloc[-1]
    assert pd.isna(last.roe) and last.roe_5y_avg == 20


def test_unknown_availability_cannot_fall_back_to_old_announcement():
    valuation = pd.DataFrame([dict(htsc_code="000001.SZ", time="2026-06-01", pettm=20, pb=2)])
    ind = pd.DataFrame([dict(htsc_code="000001.SZ", end_date="2025-12-31",
        announce_date="2026-04-01", indicator_asof_date=pd.NaT, roe=12, oper_revenue_yoy=25)])
    assert pd.isna(ff._prepare_base_frame(valuation, ind).roe_filter.iloc[0])


def test_empty_or_invalid_reports_produce_no_events():
    assert ff._build_q4_indicator_frame(pd.DataFrame(), pd.DataFrame()).empty
    invalid = income_frame([(2025, None, 100), (2025, "bad", 100)])
    assert ff._build_q4_indicator_frame(invalid, pd.DataFrame()).empty


def test_loader_filters_derived_availability_and_keeps_pre_start_warmup(tmp_path, monkeypatch):
    roots = {name: tmp_path / name for name in ["income", "roe", "valuation"]}
    for root in roots.values():
        (root / "year=2026/month=04").mkdir(parents=True)
    income = income_frame([(2024, "2025-04-01", 100), (2025, "2026-04-01", 125),
                           (2024, "2026-08-01", 80)]).rename(columns={"end_date": "report_date"})
    roe = roe_frame([(2025, "2026-04-01", 12)]).rename(columns={"end_date": "report_date"})
    val = pd.DataFrame([dict(htsc_code="000001.SZ", time="2026-06-01", pe_ttm=20.0, pb=2.0)])
    for name, frame in [("income", income), ("roe", roe), ("valuation", val)]:
        frame.to_parquet(roots[name] / "year=2026/month=04/merged.parquet", index=False)
    monkeypatch.setattr(ff, "QMT_INCOME_DIR", roots["income"])
    monkeypatch.setattr(ff, "QMT_PERSHARE_INDEX_DIR", roots["roe"])
    monkeypatch.setattr(ff, "QMT_FUNDAMENTAL_VALUATION_DIR", roots["valuation"])
    valuation, indicators = ff.load_base_threshold_frames(["000001.sz"], "2026-06-01", "2026-06-01")
    assert len(valuation) == 1 and len(indicators) == 2
    assert indicators.indicator_asof_date.max() == pd.Timestamp("2026-04-01")
    assert ff._prepare_base_frame(valuation, indicators).oper_revenue_yoy_filter.iloc[0] == 25

