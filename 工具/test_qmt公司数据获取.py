from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd
import pytest


MODULE_PATH = Path(__file__).with_name("qmt公司数据获取.py")
SPEC = importlib.util.spec_from_file_location("qmt_company_data_download", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
service = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(service)


def test_merge_asof_by_code_accepts_mixed_datetime_precision():
    left = pd.DataFrame({
        "htsc_code": ["000001.SZ", "000001.SZ"],
        "time": pd.Series(["2026-11-18", "2026-11-19"], dtype="datetime64[us]"),
    })
    right = pd.DataFrame({
        "htsc_code": ["000001.SZ"],
        "income_ttm_asof_date": pd.Series(["2026-11-18"], dtype="datetime64[ns]"),
        "revenue_ttm": [100.0],
    })

    result = service._merge_asof_by_code(left, right, "income_ttm_asof_date")

    assert result["revenue_ttm"].tolist() == [100.0, 100.0]
    assert result["time"].dtype == "datetime64[ns]"


def test_fundamental_valuation_uses_parent_profit_for_point_in_time_and_ttm():
    income = pd.DataFrame(
        [
            {
                "htsc_code": "600887.SH",
                "report_date": "2023-03-31",
                "announce_date": "2023-04-30",
                "revenue": 200.0,
                "net_profit_excl_min_int_inc": 10.0,
                "net_profit_incl_min_int_inc_after": 4.0,
            },
            {
                "htsc_code": "600887.SH",
                "report_date": "2023-12-31",
                "announce_date": "2024-04-29",
                "revenue": 1_000.0,
                "net_profit_excl_min_int_inc": 100.0,
                "net_profit_incl_min_int_inc_after": 40.0,
            },
            {
                "htsc_code": "600887.SH",
                "report_date": "2024-03-31",
                "announce_date": "2024-04-30",
                "revenue": 250.0,
                "net_profit_excl_min_int_inc": 20.0,
                "net_profit_incl_min_int_inc_after": 8.0,
            },
        ]
    )
    common_statement = pd.DataFrame(
        [
            {
                "htsc_code": "600887.SH",
                "report_date": "2024-03-31",
                "announce_date": "2024-04-30",
            }
        ]
    )
    balance = common_statement.assign(tot_shrhldr_eqy_excl_min_int=500.0)
    pershare = common_statement.assign(equity_roe=10.0, net_roe=9.0)
    capital = common_statement.assign(total_capital=100.0)
    daily = pd.DataFrame(
        [{"htsc_code": "600887.SH", "time": "2024-04-30", "close": 10.0}]
    )

    result = service.build_fundamental_valuation_frame(
        income, balance, pershare, capital, daily
    )

    assert result.loc[0, "net_profit_parent"] == 20.0
    assert result.loc[0, "net_profit_parent_ttm"] == 110.0


def test_normalize_qmt_table_frame_drops_invalid_announce_dates():
    raw = pd.DataFrame(
        {
            "m_timetag": ["20240331", "20240630", "20240930"],
            "m_anntime": ["20240430", None, "invalid-date"],
            "revenue": [100.0, 200.0, 300.0],
        }
    )

    result = service.normalize_qmt_table_frame(
        raw,
        table_name="Income",
        code="000001.SZ",
        name="平安银行",
        updated_at="2026-08-02T00:00:00",
    )

    assert result["report_date"].tolist() == [pd.Timestamp("2024-03-31")]
    assert result["announce_date"].tolist() == [pd.Timestamp("2024-04-30")]


def test_normalize_qmt_table_frame_drops_rows_when_announce_column_is_missing():
    raw = pd.DataFrame(
        {
            "m_timetag": ["20240331", "20240630"],
            "revenue": [100.0, 200.0],
        }
    )

    result = service.normalize_qmt_table_frame(
        raw,
        table_name="Income",
        code="000001.SZ",
        name="平安银行",
        updated_at="2026-08-02T00:00:00",
    )

    assert result.empty


TTM_COLUMNS = {"revenue": "revenue_ttm", "net_profit_excl_min_int_inc": "net_profit_parent_ttm"}


def income_fixture():
    return pd.DataFrame([
        ("SYNTHETIC", "2025-06-30", "2025-08-29", 400., 40.),
        ("SYNTHETIC", "2025-12-31", "2026-03-31", 1000., 100.),
        ("SYNTHETIC", "2026-06-30", "2026-08-03", 600., 60.),
    ], columns=["htsc_code", "report_date", "announce_date", *TTM_COLUMNS])


def ttm_events(raw):
    normalized = service._normalize_statement_input(raw, list(TTM_COLUMNS), "income")
    return service._add_ttm_values(normalized, TTM_COLUMNS, "income_report_date")


def revised_income():
    return pd.concat([income_fixture(), pd.DataFrame([
        ("SYNTHETIC", "2025-06-30", "2026-09-01", 350., 30.),
    ], columns=income_fixture().columns)], ignore_index=True)


def test_future_revision_keeps_past_and_updates_current_report_without_regression():
    initial = ttm_events(income_fixture())
    revised = ttm_events(revised_income())
    pd.testing.assert_frame_equal(initial, revised.iloc[:len(initial)].reset_index(drop=True), check_exact=True)
    assert revised.net_profit_parent_ttm.iloc[-2:].tolist() == [120., 130.]
    assert revised.revenue_ttm.iloc[-2:].tolist() == [1200., 1250.]
    assert revised.iloc[-1].income_report_date == pd.Timestamp("2026-06-30")
    assert revised.iloc[-1].income_announce_date == pd.Timestamp("2026-08-03")
    assert revised.iloc[-1].income_ttm_asof_date == pd.Timestamp("2026-09-01")


@pytest.mark.parametrize("cutoff", ["2025-08-29", "2026-03-31", "2026-08-03", "2026-09-01"])
def test_each_prefix_equals_full_input_asof_same_date(cutoff):
    raw = revised_income()
    full = ttm_events(raw)
    expected = full.loc[full.income_ttm_asof_date.le(pd.Timestamp(cutoff))].reset_index(drop=True)
    pd.testing.assert_frame_equal(ttm_events(raw.loc[raw.announce_date.le(cutoff)]), expected, check_exact=True)


def test_same_announcement_batch_is_applied_together_regardless_of_report_order():
    raw = revised_income()
    raw.loc[3, "announce_date"] = "2026-08-03"
    forward = ttm_events(raw)
    backward = ttm_events(raw.iloc[::-1])
    pd.testing.assert_frame_equal(forward, backward, check_exact=True)
    assert forward.net_profit_parent_ttm.iloc[-1] == 130.
    assert not forward.duplicated(["htsc_code", "income_ttm_asof_date"]).any()


def test_missing_dependency_is_null_until_available_and_does_not_delay_other_field():
    raw = income_fixture()
    raw.loc[0, "announce_date"] = "2026-09-01"
    raw.loc[0, "revenue"] = None
    result = ttm_events(raw).set_index("income_ttm_asof_date")
    assert pd.isna(result.at[pd.Timestamp("2026-08-03"), "net_profit_parent_ttm"])
    assert result.at[pd.Timestamp("2026-09-01"), "net_profit_parent_ttm"] == 120.
    assert pd.isna(result.at[pd.Timestamp("2026-09-01"), "revenue_ttm"])


def test_latest_null_revision_does_not_fall_back_to_old_number():
    raw = revised_income()
    raw.loc[3, "net_profit_excl_min_int_inc"] = None
    result = ttm_events(raw)
    assert pd.isna(result.net_profit_parent_ttm.iloc[-1])
    assert result.revenue_ttm.iloc[-1] == 1250.


def test_current_report_revision_uses_latest_value_even_when_smaller():
    raw = revised_income()
    raw.loc[3, "report_date"] = "2026-06-30"
    result = ttm_events(raw)
    assert result.net_profit_parent_ttm.iloc[-2:].tolist() == [120., 90.]
    assert result.income_announce_date.iloc[-1] == pd.Timestamp("2026-09-01")


def test_normal_sequence_without_revisions_preserves_formula_and_values():
    raw = pd.DataFrame([
        ("SYNTHETIC", "2024-03-31", "2024-04-20", 100., 10.),
        ("SYNTHETIC", "2024-06-30", "2024-08-20", 200., 20.),
        ("SYNTHETIC", "2024-09-30", "2024-10-20", 300., 30.),
        ("SYNTHETIC", "2024-12-31", "2025-03-20", 400., 40.),
        ("SYNTHETIC", "2025-03-31", "2025-04-20", 150., 15.),
        ("SYNTHETIC", "2025-06-30", "2025-08-20", 250., 25.),
        ("SYNTHETIC", "2025-09-30", "2025-10-20", 350., 35.),
        ("SYNTHETIC", "2025-12-31", "2026-03-20", 450., 45.),
    ], columns=income_fixture().columns)
    result = ttm_events(raw)
    assert result.net_profit_parent_ttm.iloc[:3].isna().all()
    assert result.net_profit_parent_ttm.iloc[3:].tolist() == [40., 45., 45., 45., 45.]
    assert result.revenue_ttm.iloc[3:].tolist() == [400., 450., 450., 450., 450.]


@pytest.mark.parametrize("value", [0., -10.])
def test_annual_zero_and_negative_values_are_valid(value):
    raw = income_fixture().iloc[[1]].copy()
    raw["net_profit_excl_min_int_inc"] = value
    result = ttm_events(raw)
    assert result.net_profit_parent_ttm.iloc[0] == value


def test_unrelated_old_revision_does_not_replace_current_report_or_create_new_event():
    raw = revised_income()
    unrelated = pd.DataFrame([("SYNTHETIC", "2018-12-31", "2026-10-01", 9999., 9999.)], columns=raw.columns)
    pd.testing.assert_frame_equal(ttm_events(raw), ttm_events(pd.concat([raw, unrelated])), check_exact=True)


def test_stocks_do_not_share_report_versions():
    raw = revised_income()
    other = income_fixture().assign(htsc_code="OTHER")
    other["net_profit_excl_min_int_inc"] *= 2
    result = ttm_events(pd.concat([raw, other]))
    assert result.loc[result.htsc_code.eq("OTHER"), "net_profit_parent_ttm"].iloc[-1] == 240.
    assert result.loc[result.htsc_code.eq("SYNTHETIC"), "net_profit_parent_ttm"].iloc[-1] == 130.


def test_empty_ttm_events_preserve_output_schema_and_input():
    raw = service._normalize_statement_input(income_fixture().iloc[:0], list(TTM_COLUMNS), "income")
    before = raw.copy(deep=True)
    result = service._add_ttm_values(raw, TTM_COLUMNS, "income_report_date")
    assert result.empty
    assert set(TTM_COLUMNS.values()) | {"income_ttm_asof_date"} <= set(result.columns)
    pd.testing.assert_frame_equal(raw, before)


def test_valuation_uses_ttm_event_date_but_preserves_original_report_date_and_other_definitions():
    common = pd.DataFrame([{"htsc_code": "SYNTHETIC", "report_date": "2025-12-31", "announce_date": "2026-03-31"}])
    daily = pd.DataFrame({"htsc_code": "SYNTHETIC", "time": ["2026-08-03", "2026-08-31", "2026-09-01", "2026-09-02"], "close": 10.})
    def build(raw):
        return service.build_fundamental_valuation_frame(raw, common.assign(tot_shrhldr_eqy_excl_min_int=500.),
            common.assign(equity_roe=10., net_roe=9.), common.assign(total_capital=100.), daily)
    result = build(revised_income())
    baseline = build(income_fixture())
    assert result.net_profit_parent_ttm.tolist() == [120., 120., 130., 130.]
    assert result.net_profit_parent.tolist() == [60.] * 4
    assert result.income_report_date.eq(pd.Timestamp("2026-06-30")).all()
    assert result.income_announce_date.eq(pd.Timestamp("2026-08-03")).all()
    assert result.pe_ttm.tolist() == pytest.approx([1000/120, 1000/120, 1000/130, 1000/130])
    unchanged = ["close", "total_capital", "total_market_val", "equity_parent", "pb", "roe", "net_roe"]
    pd.testing.assert_frame_equal(result[unchanged], baseline[unchanged], check_exact=True)
