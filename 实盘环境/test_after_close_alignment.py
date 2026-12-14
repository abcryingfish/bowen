"""收盘重算使用真实输入；覆盖日历、状态版本、缺失数据与重复执行。"""
import ast
import json
import importlib.util
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "实盘环境/实时因子"))
import realtime_factor_core as rt


def test_actual_legacy_close_is_acceptance_and_residuals_are_exactly_scoped(tmp_path):
    path = tmp_path / "factor_snapshot_2026-11-13.sqlite"
    with sqlite3.connect(path) as c:
        c.execute("create table stock_snapshots(htsc_code text,quote_at text,factors_json text)")
        c.execute("insert into stock_snapshots values (?,?,?)", ("TEST", "2026-11-13 15:00:00",
            json.dumps({"total_buy_signal":1,"top_escape_score":0})))
    frames={"total_buy_signal":pd.DataFrame([[1.]],columns=["TEST"]),
            "top_escape_score":pd.DataFrame([[1.]],columns=["TEST"])}
    reference=dict(snapshot=str(path),compared=2,accepted_residuals=[dict(code="TEST",factor="top_escape_score",snapshot=0,recomputed=1)])
    result=rt.verify_close_factor_snapshot("2026-11-13",frames,replay_reference=reference)
    assert result["compared"]==2 and result["differences"]==1
    frames["total_buy_signal"].iloc[0,0]=0
    with pytest.raises(ValueError,match="差异清单改变"):
        rt.verify_close_factor_snapshot("2026-11-13",frames,replay_reference=reference)
    frames.pop("total_buy_signal")
    with pytest.raises(ValueError,match="范围或差异清单改变"):
        rt.verify_close_factor_snapshot("2026-11-13",frames,replay_reference=reference)


def make_state():
    dates = pd.bdate_range(end="2026-11-13", periods=1300)
    close = 10 + np.sin(np.arange(1300) / 20)
    return rt.CodeRuntimeState(
        htsc_code="600000.SH", state_date="2026-11-13", history_dates=dates.strftime("%Y-%m-%d").tolist(),
        open_history=close, high_history=close+.2, low_history=close-.2, close_history=close,
        volume_history=np.full(124, 1e6), float_shares=1e8,
        chip=np.ones(100), chip_base_low=9, chip_n_bins=100,
        recent_abs_concentration=np.linspace(10, 40, 1199), cum_high=12, cum_low=8,
        prior_super_strong_no_concentration=np.array([0., 1., 0., 0.]),
        quote_adj_factor=1., quote_adj_day="2026-11-16", quote_adj_source_hash="synthetic_verified_test_input")


def test_monday_replay_retains_friday_history_and_is_idempotent():
    state = make_state()
    states = {state.htsc_code: state}
    quotes = [dict(htsc_code=state.htsc_code, open=10., high=10.2, low=9.7, last_price=10.1, pvolume=1e6)]
    before = state.chip.copy()
    one = rt.recompute_close_factors(states=states, quotes=quotes, trading_day="2026-11-16")
    two = rt.recompute_close_factors(states=states, quotes=quotes, trading_day="2026-11-16")
    for key in one["factor_dfs"]:
        pd.testing.assert_frame_equal(one["factor_dfs"][key], two["factor_dfs"][key])
    assert one["factor_dfs"]["tdx_five_day_level6_no_concentration"].iloc[0, 0] == 1
    np.testing.assert_array_equal(state.chip, before)
    assert len(state.history_dates) == 1300
    assert state.state_date == "2026-11-13"
    frame = rt._frame_for_codes(states, {state.htsc_code: quotes[0]}, [state.htsc_code], "close")
    assert len(frame) == 1301


def test_full_components_keep_mac_identity_and_chip_live_values():
    from datetime import datetime
    state=make_state()
    quote=dict(htsc_code=state.htsc_code,open=10.,high=10.2,low=9.7,last_price=10.1,pvolume=1e6)
    basic=rt.recompute_close_factors(states={state.htsc_code:state},quotes=[quote],trading_day="2026-11-16")
    full=rt.recompute_close_factors(states={state.htsc_code:state},quotes=[quote],trading_day="2026-11-16",include_components=True)
    for key in basic["factor_dfs"]:
        pd.testing.assert_frame_equal(basic["factor_dfs"][key],full["factor_dfs"][key])
    live=rt._compute_selected_chip_outputs(state,quote,datetime(2026,11,16,15))
    for key in ("concentration_total_score","chip_peak_score"):
        assert full["factor_dfs"][key].iloc[0,0] == live[key]
    assert {"cost_1pct","cost_99pct","r_condition","bottom_fishing_score","ma_class_zxw"}.issubset(full["factor_dfs"])


def test_price_scenarios_do_not_add_artificial_leading_history():
    cases = []
    for length in (21, 260, 1301):
        prices = 10 + np.sin(np.arange(length) / 9)
        cases.append(dict(length=length, positions=np.arange(length), O=prices,
                          H=prices+.2, L=prices-.2, C=prices))
    single = pd.concat([rt.evaluate_close_price_scenarios([case]) for case in cases], ignore_index=True)
    batched = rt.evaluate_close_price_scenarios(cases)
    pd.testing.assert_frame_equal(single, batched, check_exact=True)


def test_rejects_future_state_and_marks_incomplete_quotes_missing():
    state = make_state()
    quotes = [dict(htsc_code=state.htsc_code, open=10., high=10.2, low=9.7, last_price=10.1, pvolume=1e6)]
    with pytest.raises(ValueError, match="未来|当日"):
        rt.recompute_close_factors(states={state.htsc_code: state}, quotes=quotes, trading_day="2026-11-13")
    quotes[0]["high"] = np.nan
    result=rt.recompute_close_factors(states={state.htsc_code: state},quotes=quotes,trading_day="2026-11-16",include_components=True)
    assert result["invalid_quote_codes"]==[state.htsc_code]
    assert all(frame.isna().all().all() for frame in result["factor_dfs"].values())


def test_state_selection_uses_trading_day_not_yesterday_calendar_date(tmp_path):
    primary = tmp_path / "factor_state.sqlite"
    backup = tmp_path / "factor_state_before_20261116.sqlite"
    for path, trading, state in [(primary, "2026-11-17", "2026-11-16"), (backup, "2026-11-16", "2026-11-13")]:
        with sqlite3.connect(path) as c:
            c.execute("create table state_meta(key text primary key,value text)")
            c.executemany("insert into state_meta values (?,?)", [
                ("trading_day", trading), ("state_date", state),
                ("adjustment_reader_version", rt.ADJUSTMENT_READER_VERSION),
                ("formula_version",rt.FACTOR_FORMULA_VERSION)])
    assert rt.find_close_preopen_state("2026-11-16", primary) == backup
    with sqlite3.connect(backup) as c:
        c.execute("UPDATE state_meta SET value='old_formula' WHERE key='formula_version'")
    with pytest.raises(RuntimeError,match="缺少对应盘前状态"):
        rt.find_close_preopen_state("2026-11-16",primary)
    with pytest.raises(RuntimeError, match="缺少对应盘前"):
        rt.find_close_preopen_state("2026-11-12", primary)


def test_generator_routes_only_stock_close_dates_and_preserves_nonstocks():
    source = (ROOT / "ZXW因子/ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "_align_stock_close_factor")
    day = pd.Timestamp("2026-11-13")
    canonical = pd.DataFrame([[1.]], index=[day], columns=["600000.SH"])
    namespace = dict(pd=pd, np=np, CLOSE_ALIGNMENT_START_DATE=day,
        CLOSE_ALIGNED_FACTOR_KEYS={"mac_total"}, _stock_source_code_set={"600000.SH"},
        _load_aligned_close_bundle=lambda day: {"factor_dfs": {"mac_total": canonical}})
    exec(compile(ast.Module(body=[node], type_ignores=[]), "generator_route", "exec"), namespace)
    data = pd.DataFrame([[3., 4.], [0., 2.]], index=[day-pd.Timedelta(days=1), day], columns=["600000.SH", "000001.SH"])
    actual = namespace["_align_stock_close_factor"]("mac_total", data)
    assert actual.loc[day, "600000.SH"] == 1
    assert actual.loc[day, "000001.SH"] == 2
    assert actual.iloc[0].tolist() == [3., 4.]
    assert data.loc[day, "600000.SH"] == 0
    canonical = canonical.astype(bool)
    bool_input = data.astype(bool)
    numeric = namespace["_align_stock_close_factor"]("mac_total", bool_input)
    assert numeric.dtypes.eq(float).all()
    assert numeric.at[day, "600000.SH"] == 1.


def test_close_gate_rejects_mismatch_and_ignores_intraday_components(tmp_path):
    path = tmp_path / "factor_snapshot_2026-11-13.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("create table stock_snapshots(htsc_code text,quote_at text,factors_json text,factor_meta_json text)")
        conn.execute("insert into stock_snapshots values (?,?,?,?)", (
            "600000.SH", "2026-11-13 15:00:00", json.dumps({"total_buy_signal": 1, "mac_total": 3}),
            json.dumps({"total_buy_signal": {"formula_version": rt.FACTOR_FORMULA_VERSION},
                        "mac_total": {"quote_at": "2026-11-13 13:00:00", "formula_version": rt.FACTOR_FORMULA_VERSION}})))
    frame = pd.DataFrame([[0.]], index=[pd.Timestamp("2026-11-13")], columns=["600000.SH"])
    with pytest.raises(ValueError, match="拒绝发布"):
        rt.verify_close_factor_snapshot("2026-11-13", {"total_buy_signal": frame}, tmp_path, release_manifest=None)
    result = rt.verify_close_factor_snapshot("2026-11-13", {"total_buy_signal": frame+1, "mac_total": frame}, tmp_path, release_manifest=None)
    assert result["status"] == "matched" and result["compared"] == 1


def test_release_boundary_separates_legacy_evidence_but_rejects_future_old_engine(tmp_path):
    release = tmp_path / "release.json"
    release.write_text(json.dumps({"formula_version": rt.FACTOR_FORMULA_VERSION,
                                   "activated_at": "2026-11-16 16:00:00"}), encoding="utf-8")
    path = tmp_path / "factor_snapshot_2026-11-16.sqlite"
    name = "total_buy_signal"
    with sqlite3.connect(path) as conn:
        conn.execute("create table stock_snapshots(htsc_code text,quote_at text,factors_json text,factor_meta_json text)")
        conn.execute("insert into stock_snapshots values (?,?,?,?)", (
            "600000.SH", "2026-11-16 15:00:00", json.dumps({name: 1}),
            json.dumps({name: {"quote_at": "2026-11-16 15:00:00", "calculated_at": "2026-11-16 15:00:01"}})))
    frame = pd.DataFrame([[0.]], index=[pd.Timestamp("2026-11-16")], columns=["600000.SH"])
    result = rt.verify_close_factor_snapshot("2026-11-16", {name: frame}, tmp_path, release)
    assert result["status"] == "legacy_close_snapshot_only" and result["compared"] == 0
    assert result["legacy_compared"] == result["legacy_differences"] == 1
    with sqlite3.connect(path) as conn:
        meta = {name: {"quote_at": "2026-11-16 15:00:00", "calculated_at": "2026-11-16 16:00:01"}}
        conn.execute("update stock_snapshots set factor_meta_json=?", (json.dumps(meta),))
    with pytest.raises(ValueError, match="启用新版后"):
        rt.verify_close_factor_snapshot("2026-11-16", {name: frame}, tmp_path, release)
    with sqlite3.connect(path) as conn:
        meta[name]["formula_version"] = rt.FACTOR_FORMULA_VERSION
        conn.execute("update stock_snapshots set factor_meta_json=?", (json.dumps(meta),))
    with pytest.raises(ValueError, match="不一致"):
        rt.verify_close_factor_snapshot("2026-11-16", {name: frame}, tmp_path, release)
    result = rt.verify_close_factor_snapshot("2026-11-16", {name: frame + 1}, tmp_path, release)
    assert result["status"] == "matched" and result["compared"] == 1


def test_release_manifest_cannot_relax_future_checks_with_another_version(tmp_path):
    path = tmp_path / "factor_snapshot_2026-11-17.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("create table stock_snapshots(htsc_code text,quote_at text,factors_json text,factor_meta_json text)")
    release = tmp_path / "release.json"
    release.write_text(json.dumps({"formula_version": "old", "activated_at": "2099-01-01 00:00:00"}), encoding="utf-8")
    with pytest.raises(ValueError, match="发布清单"):
        rt.verify_close_factor_snapshot("2026-11-17", {}, tmp_path, release)


def test_dependency_alignment_restores_compact_dates_and_known_history(tmp_path):
    import duckdb
    source=(ROOT/"ZXW因子/ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="_align_close_dependencies")
    day=pd.Timestamp("2026-11-16")
    dates=pd.to_datetime(["2026-11-12","2026-11-13","2026-11-16"])
    directory=tmp_path/"factor=mac_total/year=2026/month=11"
    directory.mkdir(parents=True)
    pd.DataFrame({"time":dates[:2],"htsc_code":["TEST"]*2,"value":[np.nan,2.]}).to_parquet(directory/"merged.parquet",index=False)
    namespace=dict(pd=pd,np=np,Path=Path,duckdb=duckdb,CLOSE_ALIGNMENT_START_DATE=day,
        FACTOR_LIBRARY_BASE_DIR=str(tmp_path),_stock_source_code_set={"TEST"},
        PLANNED_FACTOR_TIME_RANGES={"total_buy_signal":(day,day)},
        _load_aligned_close_bundle=lambda _: {"factor_dfs":{"mac_total":pd.DataFrame([[3.]],index=[day],columns=["TEST"])}})
    exec(compile(ast.Module(body=[node],type_ignores=[]),"dependency_alignment","exec"),namespace)
    frames={"mac_total":pd.DataFrame({"TEST":[0.,0.,0.]})}
    namespace["_align_close_dependencies"](frames,bundles={"total_buy_signal"},real_dates={"TEST":dates})
    np.testing.assert_allclose(frames["mac_total"].TEST,[np.nan,2.,3.],equal_nan=True)


def test_nonstock_dependency_batch_does_not_read_stock_history(tmp_path):
    source=(ROOT/"ZXW因子/ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="_align_close_dependencies")
    day=pd.Timestamp("2026-11-16")
    namespace=dict(pd=pd,np=np,Path=Path,CLOSE_ALIGNMENT_START_DATE=day,
        FACTOR_LIBRARY_BASE_DIR=str(tmp_path),_stock_source_code_set={"000001.SZ"},
        PLANNED_FACTOR_TIME_RANGES={"total_buy_signal":(day,day)})
    exec(compile(ast.Module(body=[node],type_ignores=[]),"nonstock_dependency_alignment","exec"),namespace)
    frames={"mac_total":pd.DataFrame({"000001.SH":[2.]},index=[day])}
    expected=frames['mac_total'].copy()
    namespace['_align_close_dependencies'](frames,bundles={'total_buy_signal'},real_dates={'000001.SH':[day]})
    pd.testing.assert_frame_equal(frames['mac_total'],expected)


@pytest.mark.parametrize('bundle', ['total_buy_signal', 'tdx_bottom_alert'])
def test_dependency_alignment_ignores_unrelated_v2_write_start(tmp_path, bundle):
    source = (ROOT / 'ZXW因子/ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)
                and n.name == '_align_close_dependencies')
    day = pd.Timestamp('2026-11-20')
    dates = pd.to_datetime(['2026-11-10', '2026-11-19', '2026-11-20'])
    prior = pd.DataFrame({'TEST': [np.nan, 2.]}, index=dates[:2])
    requested = []

    def load(date):
        requested.append(pd.Timestamp(date))
        assert pd.Timestamp(date) == day, 'Must not replay old-version evidence'
        return {'factor_dfs': {'mac_total': pd.DataFrame({'TEST': [3.]}, index=[day])}}

    namespace = dict(pd=pd, np=np, CLOSE_ALIGNMENT_START_DATE=dates[0],
        _stock_source_code_set={'TEST'}, _load_aligned_close_bundle=load,
        PLANNED_FACTOR_TIME_RANGES={bundle: (day, day),
            'v2_signal_peak_valley': (pd.Timestamp('2026-08-21'), day)},
        _canonical_dependency_history={('mac_total', str(day.date())): prior})
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'dependency_scope', 'exec'), namespace)
    frames = {'mac_total': pd.DataFrame({'TEST': [99., 99., 99.]}, index=dates)}
    namespace['_align_close_dependencies'](frames, bundles={bundle},
        real_dates={'TEST': dates}, target_factor_keys={bundle})
    np.testing.assert_allclose(frames['mac_total'].TEST, [np.nan, 2., 3.], equal_nan=True)
    assert requested == [day]


def test_explicit_older_dependency_range_still_calls_version_guard():
    source = (ROOT / 'ZXW因子/ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)
                and n.name == '_align_close_dependencies')
    first, last = pd.Timestamp('2026-11-10'), pd.Timestamp('2026-11-20')

    def guarded_load(day):
        assert pd.Timestamp(day) == first
        raise ValueError('历史收盘输入登记未通过当前版本验收，拒绝发布')

    namespace = dict(pd=pd, np=np, CLOSE_ALIGNMENT_START_DATE=first,
        _stock_source_code_set={'TEST'}, _load_aligned_close_bundle=guarded_load,
        PLANNED_FACTOR_TIME_RANGES={'total_buy_signal': (first, last)},
        _canonical_dependency_history={('mac_total', str(first.date())): pd.DataFrame()})
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'dependency_scope_guard', 'exec'), namespace)
    with pytest.raises(ValueError, match='当前版本验收'):
        namespace['_align_close_dependencies'](
            {'mac_total': pd.DataFrame({'TEST': [1., 2.]}, index=[first, last])},
            bundles={'total_buy_signal'}, real_dates={'TEST': [first, last]},
            target_factor_keys={'total_buy_signal'})
