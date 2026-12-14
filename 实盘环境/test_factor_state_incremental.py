# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib.util
import copy
import subprocess
import sys
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[1]
REALTIME_DIR = ROOT / "实盘环境" / "实时因子"
PREP_PATH = REALTIME_DIR / "盘前状态准备.py"
if str(REALTIME_DIR) not in sys.path:
    sys.path.insert(0, str(REALTIME_DIR))


def load_prep():
    spec = importlib.util.spec_from_file_location("factor_state_prep_test", PREP_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_default_state_path_is_single_rolling_file():
    prep = load_prep()
    assert prep.DEFAULT_STATE_DB == Path(r"D:\database\realtime_factor_state\factor_state.sqlite")


def test_state_records_adjustment_reader_version_and_old_state_requires_repair(tmp_path):
    prep = load_prep()
    daily, equity = market_frames('301999.SZ', ['2026-09-22']) if 'market_frames' in globals() else (None, None)
    if daily is None:
        dates = pd.to_datetime(['2026-09-22'])
        daily = pd.DataFrame(dict(htsc_code='301999.SZ', time=dates, open=[10.], high=[10.2], low=[9.8], close=[10.], volume=[1000.]))
        equity = pd.DataFrame(dict(htsc_code='301999.SZ', time=dates, turnover_rate=[1.], floating_market_val=[1000000.], close=[10.]))
    state = prep.build_states(daily, equity, '2026-09-22')[0]
    db = tmp_path / 'state.sqlite'
    prep.save_runtime_states(db, [state], trading_day='2026-09-23')
    assert not prep._history_price_repair_required(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM state_meta WHERE key='adjustment_reader_version'")
        conn.commit()
    assert prep._history_price_repair_required(db)


def test_prep_cli_writes_utf8_chinese_help():
    result = subprocess.run(
        [sys.executable, str(PREP_PATH), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0
    assert "盘前准备实时三因子状态缓存" in result.stdout


def test_fill_adj_factor_uses_last_known_value_per_code():
    prep = load_prep()
    daily = pd.DataFrame({
        "htsc_code": ["000001.SZ"] * 3,
        "time": pd.to_datetime(["2026-07-15", "2026-07-16", "2026-07-17"]),
        "close": [10.0, 11.0, 12.0],
    })
    factors = pd.DataFrame({
        "htsc_code": ["000001.SZ"],
        "time": pd.to_datetime(["2026-07-15"]),
        "adj_factor": [2.5],
    })
    result = prep.apply_backward_adjustment(daily, factors)
    assert result["adj_factor"].tolist() == [2.5, 2.5, 2.5]
    assert result["adj_factor_date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2026-07-15",
        "2026-07-15",
        "2026-07-15",
    ]
    assert result["close"].tolist() == [25.0, 27.5, 30.0]


@pytest.mark.parametrize("code_dtype", ["object", "category", "string"])
def test_adjustment_code_normalization_preserves_matching_and_no_event(code_dtype):
    prep = load_prep()
    daily = pd.DataFrame({
        "htsc_code": [" 000001.sz ", "000001.SZ", " 301999.sz "],
        "time": pd.to_datetime(["2026-09-22", "2026-09-23", "2026-09-23"]),
        "close": [10., 12., 20.],
    })
    factors = pd.DataFrame({
        "htsc_code": ["000001.sz", " 000001.SZ "],
        "time": pd.to_datetime(["2026-09-21", "2026-09-23"]),
        "adj_factor": [2., 3.],
    })
    daily["htsc_code"] = daily["htsc_code"].astype(code_dtype)
    factors["htsc_code"] = factors["htsc_code"].astype(code_dtype)
    original_daily, original_factors = daily.copy(), factors.copy()
    result = prep.apply_backward_adjustment(daily, factors)
    assert result["htsc_code"].tolist() == ["000001.SZ", "000001.SZ", "301999.SZ"]
    assert result["close"].tolist() == [20., 36., 20.]
    assert pd.isna(result.iloc[-1]["adj_factor_date"])
    pd.testing.assert_frame_equal(daily, original_daily)
    pd.testing.assert_frame_equal(factors, original_factors)


def test_adjustment_categorical_code_sets_can_differ():
    prep = load_prep()
    daily = pd.DataFrame({
        "htsc_code": pd.Categorical(["000001.sz", "301999.sz"]),
        "time": pd.to_datetime(["2026-09-23", "2026-09-23"]), "close": [10., 20.],
    })
    factors = pd.DataFrame({
        "htsc_code": pd.Categorical(["000001.sz"]),
        "time": pd.to_datetime(["2026-09-22"]), "adj_factor": [2.],
    })
    result = prep.apply_backward_adjustment(daily, factors)
    assert result["close"].tolist() == [20., 20.]
    assert result["htsc_code"].dtype == object


def test_adjustment_empty_daily_preserves_code_type():
    prep = load_prep()
    daily = pd.DataFrame({"htsc_code": pd.Series(dtype=object),
                          "time": pd.Series(dtype="datetime64[ns]"),
                          "close": pd.Series(dtype=float)})
    factors = pd.DataFrame({"htsc_code": ["000001.sz"],
                            "time": pd.to_datetime(["2026-09-22"]), "adj_factor": [2.]})
    result = prep.apply_backward_adjustment(daily, factors)
    assert result.empty
    assert result["htsc_code"].dtype == object


def test_fill_adj_factor_preserves_unknown_latest_factor():
    prep = load_prep()
    daily = pd.DataFrame({
        "htsc_code": ["000001.SZ"],
        "time": pd.to_datetime(["2026-07-17"]),
        "close": [12.0],
    })
    factors = pd.DataFrame({
        "htsc_code": ["000001.SZ", "000001.SZ"],
        "time": pd.to_datetime(["2026-07-15", "2026-07-16"]),
        "adj_factor": [2.5, np.nan],
    })

    result = prep.apply_backward_adjustment(daily, factors)

    # D17: an existing invalid event must remain unknown, not fall back to an older multiplier.
    assert np.isnan(result.loc[0, "adj_factor"])
    assert np.isnan(result.loc[0, "close"])
    assert result.loc[0, "raw_close"] == 12.0
    assert result.loc[0, "adj_factor_date"] == pd.Timestamp("2026-07-16")


def test_incremental_quote_converts_adjusted_prices_back_to_raw():
    prep = load_prep()
    row = SimpleNamespace(
        htsc_code="000001.SZ",
        close=30.0,
        open=25.0,
        high=32.5,
        low=22.5,
        volume=1000.0,
        adj_factor=2.5,
    )

    quote = prep._quote_from_adjusted_row(row, pd.Timestamp("2026-07-17"))

    assert quote["last_price"] == 12.0
    assert quote["open"] == 10.0
    assert quote["high"] == 13.0
    assert quote["low"] == 9.0
    assert quote["volume"] == 1000.0


def test_append_history_keeps_only_latest_limit():
    prep = load_prep()
    values = np.arange(5, dtype=np.float64)
    dates, trimmed = prep.append_history(["1", "2", "3", "4", "5"], values, "6", 5.0, limit=5)
    assert dates == ["2", "3", "4", "5", "6"]
    assert trimmed.tolist() == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_incremental_lookback_covers_long_state_gap():
    prep = load_prep()
    assert prep.incremental_lookback_days(
        pd.Timestamp("2026-05-01"),
        "2026-07-17",
    ) >= 78


def test_chip_state_calculation_works_after_loading_prep_module():
    prep = load_prep()
    costs, state, _ = prep._compute_chouma_cost_series_with_state(
        np.asarray([10.0, 11.0, 12.0]),
        np.asarray([9.0, 10.0, 11.0]),
        np.asarray([9.5, 10.5, 11.5]),
        np.asarray([100.0, 110.0, 120.0]),
        np.asarray([1.0, 1.0, 1.0]),
        prep._COST_PERCENTILES,
        pd.date_range("2026-01-01", periods=3),
        state=None,
        min_d=prep.CHOUMA_MIN_D,
        ac=prep.CHOUMA_AC,
        use_volume=prep.CHOUMA_USE_VOLUME,
    )

    assert costs.shape == (99, 3)
    assert state["n_bins"] > 0


def test_full_state_build_keeps_effective_adjustment_factor_date():
    prep = load_prep()
    dates = pd.bdate_range("2025-06-02", periods=270)
    raw_close = np.linspace(10.0, 15.0, len(dates))
    daily = pd.DataFrame({
        "htsc_code": "000001.SZ",
        "time": dates,
        "open": raw_close - 0.1,
        "high": raw_close + 0.2,
        "low": raw_close - 0.2,
        "close": raw_close,
        "volume": np.full(len(dates), 1_000_000.0),
    })
    factors = pd.DataFrame({
        "htsc_code": ["000001.SZ"],
        "time": [dates[0]],
        "adj_factor": [2.0],
    })
    adjusted = prep.apply_backward_adjustment(daily, factors)
    equity = pd.DataFrame({
        "htsc_code": "000001.SZ",
        "time": dates,
        "turnover_rate": np.full(len(dates), 1.0),
        "floating_market_val": raw_close * 100_000_000.0,
        "close": raw_close,
    })

    prior = prep.compute_prior_states_wide(adjusted, equity)
    states = prep.build_states(
        adjusted,
        equity,
        dates[-1].strftime("%Y-%m-%d"),
        prior_by_code=prior,
    )

    assert len(states) == 1
    assert states[0].chip_n_bins > 0
    assert len(states[0].prior_super_strong_no_concentration) == 4
    assert states[0].last_adj_factor == 2.0
    assert states[0].last_adj_factor_date == dates[0].strftime("%Y-%m-%d")


def market_frames(code, dates):
    dates = pd.to_datetime(dates)
    close = np.arange(len(dates), dtype=float) * 0.1 + 10.0
    daily = pd.DataFrame(dict(htsc_code=code, time=dates, open=close,
                              high=close + 0.2, low=close - 0.2, close=close,
                              volume=np.full(len(dates), 1000.0), adj_factor=1.0,
                              adj_factor_date=pd.NaT))
    equity = pd.DataFrame(dict(htsc_code=code, time=dates, turnover_rate=1.0,
                               floating_market_val=close * 100000.0, close=close))
    return daily, equity


@pytest.mark.parametrize('bars', [1, 2, 3, 4, 259])
def test_new_stock_saved_before_260_bars_and_round_trip(tmp_path, bars):
    prep = load_prep()
    daily, equity = market_frames('301999.SZ', pd.bdate_range('2025-01-02', periods=bars))
    target = str(daily.time.iloc[-1].date())
    states = prep.prepare_states({}, daily, equity, target_date=target)
    s = states['301999.SZ']
    assert len(s.history_dates) == bars
    assert s.state_date == target
    assert s.chip.size > 0
    assert len(s.prior_super_strong_no_concentration) == 4
    if bars < 250:
        assert not s.prior_super_strong_no_concentration.any()
    db = tmp_path / 'state.sqlite'
    prep.save_runtime_states(db, states.values(), trading_day=target)
    loaded = prep.load_runtime_states(db)['301999.SZ']
    assert loaded.history_dates == s.history_dates
    np.testing.assert_array_equal(loaded.close_history, s.close_history)


def test_new_stock_is_added_even_when_old_stock_already_latest():
    prep = load_prep()
    old_daily, old_eq = market_frames('000001.SZ', ['2026-09-21', '2026-09-22'])
    old = prep.build_states(old_daily, old_eq, '2026-09-22')[0]
    new_daily, new_eq = market_frames('301999.SZ', ['2026-09-22'])
    states = prep.prepare_states({old.htsc_code:old}, pd.concat([old_daily,new_daily]),
                                pd.concat([old_eq,new_eq]), target_date='2026-09-22')
    assert set(states) == {'000001.SZ','301999.SZ'}
    assert states['000001.SZ'] is old
    assert states['301999.SZ'].history_dates == ['2026-09-22']


def test_per_stock_cursor_corrects_label_and_backfills_before_global_latest():
    prep = load_prep()
    daily, equity = market_frames('000001.SZ', ['2026-07-07','2026-07-09'])
    state = prep.build_states(daily.iloc[:1], equity.iloc[:1], '2026-07-16')[0]
    state.state_date = '2026-07-16'  # 模拟旧版统一截止日期。
    out = prep.prepare_states({state.htsc_code:state}, daily, equity, target_date='2026-07-16')
    assert out[state.htsc_code].history_dates == ['2026-07-07','2026-07-09']
    assert out[state.htsc_code].state_date == '2026-07-09'
    before = out[state.htsc_code].close_history.copy()
    out = prep.prepare_states(out, daily, equity, target_date='2026-07-16')
    np.testing.assert_array_equal(out[state.htsc_code].close_history, before)
    assert len(out[state.htsc_code].history_dates) == 2


def test_historical_insertion_rebuilds_only_affected_stock():
    prep = load_prep()
    daily, equity = market_frames('000001.SZ', ['2026-09-18','2026-09-21','2026-09-22'])
    gap = prep.build_states(daily.iloc[[0,2]], equity, '2026-09-22')[0]
    other_d, other_e = market_frames('000002.SZ', ['2026-09-22'])
    other = prep.build_states(other_d, other_e, '2026-09-22')[0]
    out = prep.prepare_states({gap.htsc_code:gap,other.htsc_code:other}, pd.concat([daily,other_d]),
                             pd.concat([equity,other_e]),target_date='2026-09-22')
    assert out[gap.htsc_code] is not gap
    assert out[other.htsc_code] is other
    assert out[gap.htsc_code].history_dates == ['2026-09-18','2026-09-21','2026-09-22']


def test_missing_equity_keeps_raw_history_and_can_initialize_later():
    prep = load_prep()
    daily, equity = market_frames('301999.SZ', ['2026-09-22'])
    states = prep.prepare_states({}, daily, equity.iloc[:0],target_date='2026-09-22')
    s = states['301999.SZ']
    assert s.history_dates == ['2026-09-22'] and s.chip.size == 0
    provider = prep.default_chip_provider_factory(states)
    outputs = provider(['301999.SZ'], [{'htsc_code':'301999.SZ','last_price':10.0}],
                       pd.Timestamp('2026-09-23 15:00').to_pydatetime())
    assert outputs['301999.SZ'] == {}  # 缺输入应未知，不是零信号
    states = prep.prepare_states(states, daily, equity,target_date='2026-09-22', full_history_inputs=True)
    assert states['301999.SZ'].chip.size > 0 and states['301999.SZ'].float_shares > 0


def test_future_state_and_duplicate_input_rejected():
    prep = load_prep()
    daily, equity = market_frames('000001.SZ', ['2026-09-21','2026-09-22'])
    state = prep.build_states(daily,equity,'2026-09-22')[0]
    with pytest.raises(ValueError,match='超前'):
        prep.prepare_states({state.htsc_code:state},daily.iloc[:1],equity.iloc[:1],target_date='2026-09-21')
    with pytest.raises(ValueError,match='重复'):
        prep.prepare_states({},pd.concat([daily,daily]),equity,target_date='2026-09-22')


def test_incremental_new_stock_with_one_day_history_is_safe():
    prep = load_prep()
    daily,equity = market_frames('301999.SZ',pd.bdate_range('2026-09-17',periods=5))
    state = prep.build_states(daily.iloc[:1],equity.iloc[:1],'2026-09-17')[0]
    result = prep.prepare_states({state.htsc_code:state},daily,equity,target_date='2026-09-23')
    assert result[state.htsc_code].history_dates == daily.time.dt.strftime('%Y-%m-%d').tolist()
    assert len(result[state.htsc_code].prior_super_strong_no_concentration) == 4
    assert not result[state.htsc_code].prior_super_strong_no_concentration.any()


def test_existing_source_zero_prices_are_preserved_without_invention():
    prep = load_prep()
    daily, equity = market_frames('300029.SZ',['2026-07-07','2026-07-08','2026-07-09'])
    daily.loc[1:,['open','high','low','close']] = 0.0
    old = prep.build_states(daily.iloc[:1],equity.iloc[:1],'2026-07-07')[0]
    states = prep.prepare_states({old.htsc_code:old},daily,equity,target_date='2026-07-16')
    assert states[old.htsc_code].close_history.tolist() == [10.0,0.0,0.0]
    assert states[old.htsc_code].state_date == '2026-07-09'
    provider = prep.default_chip_provider_factory(states)
    outputs = provider([old.htsc_code], [{'htsc_code':old.htsc_code,'last_price':0.0,'high':0.0,'low':0.0}],
                       pd.Timestamp('2026-07-09 15:00').to_pydatetime())
    assert outputs[old.htsc_code] == {}  # 非法价格不能作为有效零信号


def test_tail_signal_optimization_matches_daily_replay():
    prep = load_prep()
    daily,equity = market_frames('000001.SZ',pd.bdate_range('2025-01-02',periods=280))
    original = prep.build_states(daily.iloc[:270],equity.iloc[:270],str(daily.time.iloc[269].date()))[0]
    bulk = {original.htsc_code:copy.deepcopy(original)}
    replay = {original.htsc_code:copy.deepcopy(original)}
    prep.update_states_incremental(bulk,daily.iloc[270:],equity)
    for _, day in daily.iloc[270:].groupby('time'):
        prep.update_states_incremental(replay,day,equity)
    actual, expected = bulk[original.htsc_code],replay[original.htsc_code]
    assert actual.history_dates == expected.history_dates and actual.state_date == expected.state_date
    for field in ('open_history','close_history','volume_history','chip','recent_abs_concentration','prior_super_strong_no_concentration'):
        np.testing.assert_array_equal(getattr(actual,field),getattr(expected,field))


def prepared_store(tmp_path):
    prep = load_prep()
    daily, equity = market_frames('301999.SZ', ['2026-09-22'])
    state = prep.build_states(daily, equity, '2026-09-22')[0]
    states = {state.htsc_code: state}
    db = tmp_path / 'state.sqlite'
    prep.save_runtime_states(db, states.values(), trading_day='2026-09-23')
    return prep, db, states


def test_unchanged_store_performs_no_write_backup_or_cleanup(tmp_path, monkeypatch):
    prep, db, states = prepared_store(tmp_path)
    before = (db.stat().st_mtime_ns, db.read_bytes())
    def forbidden(*args, **kwargs):
        pytest.fail('无变化时不能写库、备份或清理')
    for name in ('save_runtime_states', '_daily_state_backup', '_prune_state_backups'):
        monkeypatch.setattr(prep, name, forbidden)
    assert prep.persist_prepared_states(db, states, trading_day='2026-09-23') == 0
    assert before == (db.stat().st_mtime_ns, db.read_bytes())
    assert not list(tmp_path.glob('state_before_*'))
    # SQLite 只读打开 WAL 库也可能创建空 WAL/共享内存，不代表有状态写入。
    wal = db.with_name(db.name + '-wal')
    assert not wal.exists() or wal.stat().st_size == 0


@pytest.mark.parametrize('change', ['trading_day', 'price', 'chip', 'new_stock', 'metadata'])
def test_same_date_real_changes_are_not_skipped(tmp_path, change):
    prep, db, states = prepared_store(tmp_path)
    trading_day = '2026-09-23'
    if change == 'trading_day':
        trading_day = '2026-09-24'
    elif change == 'price':
        states['301999.SZ'].close_history[-1] += 0.5
    elif change == 'chip':
        states['301999.SZ'].chip[0] += 0.5
    elif change == 'new_stock':
        new = copy.deepcopy(states['301999.SZ'])
        new.htsc_code = '301998.SZ'
        states[new.htsc_code] = new
    else:
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE state_meta SET value='0' WHERE key='code_count'")
            conn.commit()
    assert prep.persist_prepared_states(db, states, trading_day=trading_day,
                                        now=datetime(2026, 9, 24, 8)) == len(states)
    assert prep._state_db_matches(db, states, trading_day, check_integrity=True)
    backups = list(tmp_path.glob('state_before_*.sqlite'))
    assert len(backups) == 1
    old = prep.load_runtime_states(backups[0])
    assert set(old) == {'301999.SZ'}
    assert old['301999.SZ'].close_history[-1] == 10.0


def test_same_day_reuses_first_preupdate_version(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    prep.persist_prepared_states(db, states, trading_day='2026-09-24', now=datetime(2026, 9, 24, 8))
    backup = next(tmp_path.glob('state_before_*.sqlite'))
    original = backup.read_bytes()
    states['301999.SZ'].close_history[-1] = 11.0
    prep.persist_prepared_states(db, states, trading_day='2026-09-24', now=datetime(2026, 9, 24, 9))
    assert list(tmp_path.glob('state_before_*.sqlite')) == [backup]
    assert backup.read_bytes() == original
    assert prep.load_runtime_states(db)['301999.SZ'].close_history[-1] == 11.0


def seed_backups(prep, db):
    for day in range(17, 24):
        prep._daily_state_backup(db, datetime(2026, 9, day, 8))
    earliest = db.with_name('state_before_20260923_080000_000000.sqlite')
    duplicate = db.with_name('state_before_20260923_090000_000000.sqlite')
    duplicate.write_bytes(earliest.read_bytes())


def test_retention_keeps_first_version_of_latest_five_dates(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    seed_backups(prep, db)
    unrelated = tmp_path / 'unrelated.sqlite'
    unrelated.write_bytes(b'keep')
    partial = tmp_path / 'state_before_20260916_080000_000000.sqlite.partial'
    partial.write_bytes(b'partial')
    invalid = tmp_path / 'state_before_20260230_080000_000000.sqlite'
    invalid.write_bytes(b'keep')
    prep.persist_prepared_states(db, states, trading_day='2026-09-24', now=datetime(2026, 9, 24, 8))
    groups = prep._state_backups(db)
    assert sorted(groups) == ['20260920', '20260921', '20260922', '20260923', '20260924']
    assert all(len(paths) == 1 for paths in groups.values())
    assert groups['20260923'][0].name == 'state_before_20260923_080000_000000.sqlite'
    assert unrelated.read_bytes() == b'keep' and partial.read_bytes() == b'partial'
    assert invalid.read_bytes() == b'keep'


@pytest.mark.parametrize('failure', ['save', 'validation'])
def test_failed_save_or_readback_preserves_all_backups(tmp_path, monkeypatch, failure):
    prep, db, states = prepared_store(tmp_path)
    seed_backups(prep, db)
    before = {p.name: p.read_bytes() for p in tmp_path.glob('state_before_*.sqlite')}
    if failure == 'save':
        def fail(*args, **kwargs):
            raise RuntimeError('模拟保存失败')
        monkeypatch.setattr(prep, 'save_runtime_states', fail)
    else:
        real_save = prep.save_runtime_states
        def wrong_day(path, values, *, trading_day):
            return real_save(path, values, trading_day='1900-01-01')
        monkeypatch.setattr(prep, 'save_runtime_states', wrong_day)
    with pytest.raises((RuntimeError, ValueError)):
        prep.persist_prepared_states(db, states, trading_day='2026-09-24', now=datetime(2026, 9, 24, 8))
    for name, content in before.items():
        assert (tmp_path / name).read_bytes() == content
    assert len(prep._state_backups(db)) == 8


def test_initial_creation_validates_without_preupdate_backup(tmp_path):
    prep, source, states = prepared_store(tmp_path)
    db = tmp_path / 'initial.sqlite'
    assert prep.persist_prepared_states(db, states, trading_day='2026-09-23') == 1
    assert prep._state_db_matches(db, states, '2026-09-23', check_integrity=True)
    assert prep._state_backups(db) == {}


def test_cleanup_defers_busy_legacy_wal_backup(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    seed_backups(prep, db)
    old = prep._state_backups(db)['20260917'][0]
    with closing(sqlite3.connect(old)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('BEGIN IMMEDIATE')
        prep.persist_prepared_states(db, states, trading_day='2026-09-24', now=datetime(2026, 9, 24, 8))
        assert old.exists()
        conn.rollback()
    prep._prune_state_backups(db)
    assert not old.exists()


def test_corrupt_retained_backup_blocks_all_cleanup(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    seed_backups(prep, db)
    broken = prep._state_backups(db)['20260922'][0]
    broken.write_bytes(b'not a database')
    before = set(tmp_path.glob('state_before_*.sqlite'))
    with pytest.raises(sqlite3.DatabaseError):
        prep._prune_state_backups(db)
    assert set(tmp_path.glob('state_before_*.sqlite')) == before


def write_adjustment_fixture(tmp_path, frame):
    for (year, month), group in frame.groupby([frame.time.dt.year, frame.time.dt.month]):
        path = tmp_path / f'year={year}' / f'month={month:02d}' / 'merged.parquet'
        path.parent.mkdir(parents=True, exist_ok=True)
        group.to_parquet(path, index=False)


def test_batch_adjustment_covers_trading_history_not_calendar_row_count(tmp_path):
    prep = load_prep()
    dates = pd.bdate_range('2025-01-02', periods=80)
    daily, _ = market_frames('000001.SZ', dates)
    calendar = pd.date_range(dates[0] - pd.Timedelta(days=2), dates[-1])
    factors = pd.DataFrame({'htsc_code':'000001.SZ','time':calendar,'adj_factor':2.5})
    write_adjustment_fixture(tmp_path, factors)
    loaded = prep._read_recent_adj_factors(tmp_path, str(dates[-1].date()), 80, daily=daily)
    adjusted = prep.apply_backward_adjustment(daily.drop(columns=['adj_factor','adj_factor_date']), loaded)
    assert (adjusted.adj_factor == 2.5).all()
    np.testing.assert_array_equal(adjusted.close, daily.close * 2.5)
    assert len(loaded) > 90  # 旧 days+10 截断会漏掉最早的交易日。


def test_batch_adjustment_keeps_per_stock_anchor_and_no_event_fallback(tmp_path):
    prep = load_prep()
    d1,_ = market_frames('000001.SZ', ['2026-09-21','2026-09-22'])
    d2,_ = market_frames('000002.SZ', ['2026-09-22'])
    d3,_ = market_frames('301999.SZ', ['2026-09-22'])
    factors = pd.DataFrame({'htsc_code':['000001.SZ']*4 + ['000002.SZ']*2,
        'time':pd.to_datetime(['2020-01-01','2026-09-20','2026-09-22','2026-09-23','2026-09-19','2026-09-23']),
        'adj_factor':[1.5,2.,3.,9.,4.,9.]})
    write_adjustment_fixture(tmp_path,factors)
    daily=pd.concat([d1,d2,d3],ignore_index=True)
    loaded=prep._read_recent_adj_factors(tmp_path,'2026-09-22',1300,daily=daily)
    assert len(loaded)==3
    result=prep.apply_backward_adjustment(daily.drop(columns=['adj_factor','adj_factor_date']),loaded)
    assert result.adj_factor.tolist()==[2.,3.,4.,1.]
    assert loaded.time.max()<=pd.Timestamp('2026-09-22')
    legacy=prep._read_recent_adj_factors(tmp_path,'2026-09-22',1)
    assert legacy.time.min()==pd.Timestamp('2020-01-01')


def test_batch_adjustment_duplicate_key_rejected(tmp_path):
    prep=load_prep()
    daily,_=market_frames('000001.SZ',['2026-09-22'])
    factors=pd.DataFrame({'htsc_code':['000001.SZ']*2,'time':pd.to_datetime(['2026-09-22']*2),'adj_factor':[2.,3.]})
    write_adjustment_fixture(tmp_path,factors)
    with pytest.raises(ValueError,match='重复'):
        prep._read_recent_adj_factors(tmp_path,'2026-09-22',1300,daily=daily)


def test_price_repair_rebuilds_only_changed_stock_and_is_idempotent():
    prep=load_prep()
    daily,equity=market_frames('000001.SZ',pd.bdate_range('2025-01-02',periods=260))
    target=str(daily.time.iloc[-1].date())
    old=prep.build_states(daily,equity,target)[0]
    d2,e2=market_frames('301999.SZ',[target])
    other=prep.build_states(d2,e2,target)[0]
    corrected=daily.copy()
    corrected.loc[:40,['open','high','low','close']] *= 2
    expected=prep.build_states(corrected,equity,target)[0]
    inputs=pd.concat([corrected,d2],ignore_index=True)
    equities=pd.concat([equity,e2],ignore_index=True)
    states=prep.prepare_states({old.htsc_code:old,other.htsc_code:other},inputs,equities,
                               target_date=target,repair_history_prices=True)
    assert states[old.htsc_code] is not old
    assert states[other.htsc_code] is other
    for field in ('open_history','close_history','chip','recent_abs_concentration','prior_super_strong_no_concentration'):
        np.testing.assert_array_equal(getattr(states[old.htsc_code],field),getattr(expected,field))
    repaired=states[old.htsc_code]
    again=prep.prepare_states(states,inputs,equities,target_date=target,repair_history_prices=True)
    assert again[old.htsc_code] is repaired


def test_price_repair_preserves_cached_positive_row_when_source_is_zero():
    prep=load_prep()
    daily,equity=market_frames('000001.SZ',pd.bdate_range('2026-09-17',periods=5))
    target=str(daily.time.iloc[-1].date())
    old=prep.build_states(daily,equity,target)[0]
    incoming=daily.copy()
    incoming.loc[1,['open','high','low','close']]=0.
    incoming.loc[3,['open','high','low','close']]*=2.
    expected=incoming.copy()
    expected.loc[1,['open','high','low','close']]=daily.loc[1,['open','high','low','close']]
    reference=prep.build_states(expected,equity,target)[0]
    states=prep.prepare_states({old.htsc_code:old},incoming,equity,target_date=target,repair_history_prices=True)
    assert incoming.loc[1,'close']==0.  # 未修改调用者数据或行情源。
    for field in ('open_history','high_history','low_history','close_history','chip'):
        np.testing.assert_array_equal(getattr(states[old.htsc_code],field),getattr(reference,field))
    before=states[old.htsc_code]
    assert prep.prepare_states(states,incoming,equity,target_date=target,repair_history_prices=True)[old.htsc_code] is before
