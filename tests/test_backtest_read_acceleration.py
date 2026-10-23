"""读取加速及进度防回归：原生 feed 与实际策略逐笔/逐日对照。"""
import importlib
import itertools
import json
import sys
from pathlib import Path
from unittest.mock import patch

import backtrader as bt
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "backtrader"))
import settings
from models.zxw_data_pipeline import zxw_view_results_full as pipeline
from models.zxw_legacy_mac_kdj_bottom import zxw_view_results_legacy as snapshot
from models.ths_monthly_threshold.runner import create_ths_cerebro
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import create_financing_cerebro


def make_frame():
    days = pd.bdate_range("2020-01-02", periods=70)
    rows = []
    for code in ["000003.SZ", "000001.SZ", "000002.SZ"]:
        for i, day in enumerate(days):
            if code == "000003.SZ" and (i < 4 or i in (12, 13)):
                continue
            price = 10 * (1.018 ** (i % 50))
            buy, sell = float(i % 8 == 0), float(i % 11 == 5)
            rows.append(dict(time=day, htsc_code=code, open=price * .995, high=price * 1.02,
                low=price * .98, close=price, volume=1e6, strong_buy_signal=buy,
                strong_sell_signal=sell, total_buy_signal=buy, total_sell_signal=sell,
                total_buy_signal_adjusted=buy, sell_combo_signal=sell, rsi_sell_combo=sell,
                bottom_fishing_score=buy * 5, mac_total=buy, block_halving_future_buy=0.,
                kdj_signal=buy, obv_bullish=buy, bottom_score=buy * 5, rsi6=70., rsi24=60.,
                buy_signal=buy, sell_signal=sell))
    return pd.DataFrame(rows), days


def slow_frames(codes, frame):
    for code in codes:
        yield code, frame[frame.htsc_code == code].copy().sort_values("time").reset_index(drop=True)


@pytest.mark.parametrize("feed", [settings.FactorPandasData, pipeline.FactorPandasData, snapshot.FactorPandasData])
@pytest.mark.parametrize("indexed", [False, True])
def test_all_feed_fields_dates_missing_values_and_restart(feed, indexed):
    frame, _ = make_frame()
    frame = frame[frame.htsc_code == "000001.SZ"].copy()
    frame.loc[frame.index[3], "close"] = np.nan
    frame = frame.drop(columns=["rsi24", "mac_total", "strong_sell_signal"])
    if indexed:
        frame = frame.set_index("time")
    arrays = []
    for fast in (False, True):
        with patch.object(settings.FastPandasData, "_load", settings.FastPandasData._load if fast else bt.feeds.PandasData._load):
            c = bt.Cerebro(stdstats=False)
            feed_args = {} if indexed else {"datetime": "time"}
            data = feed(dataname=frame, **feed_args)
            c.adddata(data)
            c.run()
            first = {name: np.array(getattr(data.lines, name).array) for name in data.getlinealiases()}
            c.run()
            for name, values in first.items():
                np.testing.assert_array_equal(values, np.array(getattr(data.lines, name).array))
            arrays.append(first)
    for name in arrays[0]:
        np.testing.assert_array_equal(arrays[0][name], arrays[1][name])


CASES = [
    ("zxw_factor_check_only.factor_check_strategy", "FactorCheckZxwStrategy", "zxw"),
    ("zxw_factor_check_profit_threshold_dual_assumption.profit_threshold_strategy", "FactorCheckProfitThresholdDualAssumptionZxwStrategy", "zxw"),
    ("zxw_factor_check_profit_threshold_dual_assumption_legacy.profit_threshold_strategy", "FactorCheckProfitThresholdDualAssumptionZxwStrategy", "zxw"),
    ("zxw_factor_check_sell_signal_step_position.profit_threshold_strategy", "FactorCheckSellSignalStepPositionZxwStrategy", "zxw"),
    ("zxw_factor_check_sell_signal_profit20_step_position.profit_threshold_strategy", "FactorCheckSellSignalProfit20StepPositionZxwStrategy", "zxw"),
    ("zxw_factor_check_sell_signal_profit20_step_position_financing.profit_threshold_strategy", "FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy", "financing"),
    ("zxw_legacy_mac_kdj_bottom.zxw_view_results_legacy", "MacKdjBottomScoreBuyAndHoldStrategy", "snapshot"),
    ("configurable_signal_rules.strategy", "ConfigurableSignalStrategy", "configurable"),
    ("ths_monthly_threshold.strategy", "ThsMonthlyThresholdStrategy", "ths"),
]


@pytest.mark.parametrize("module,name,kind", CASES)
def test_strategy_orders_nav_positions_and_financing_equal(module, name, kind):
    strategy = getattr(importlib.import_module("models." + module), name)
    frame, days = make_frame()
    codes = ["000003.SZ", "000002.SZ", "missing", "000001.SZ"]
    factory = dict(zxw=pipeline.create_cerebro, financing=create_financing_cerebro,
        snapshot=snapshot.create_cerebro, configurable=settings.create_cerebro, ths=create_ths_cerebro)[kind]
    params = {}
    if kind == "snapshot":
        frame["obv_bullish"] = 0.0
    if kind in ("zxw", "financing"):
        params["initial_target_weight_by_code"] = {"000001.SZ": .02, "000002.SZ": .02}
    if kind == "financing":
        from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import align_schedule
        params["ep_schedule"] = align_schedule(pd.DataFrame({"signal_date": days,
            "ep": [.06 if i % 20 < 10 else .04 for i in range(len(days))]}), days, days).to_dict("records")
    runs = []
    events = []
    for fast in (False, True):
        with patch.object(bt.Order, "refbasis", itertools.count(1)), \
             patch.object(settings.FastPandasData, "_load", settings.FastPandasData._load if fast else bt.feeds.PandasData._load), \
             patch.object(pipeline, "iter_code_frames", settings.iter_code_frames if fast else slow_frames), \
             patch.object(snapshot, "iter_code_frames", settings.iter_code_frames if fast else slow_frames):
            c = factory(codes, frame, verbose=False)
            c.addstrategy(strategy, **params)
            if fast:
                settings.attach_backtest_progress(c, lambda *args: events.append(args), days, "主策略", 43, 45, 75)
            s = c.run()[0]
            records = {key: getattr(s, key, []) for key in ("order_log", "daily_value_log", "position_log", "trade_log")}
            records.update(nav=c.broker.getvalue(), financing=getattr(c.broker, "financing_log", []),
                execution=getattr(c.broker, "execution_log", []), allocation=getattr(s, "ep_allocation_log", []))
            runs.append(records)
    assert runs[0]["order_log"], "fixture must execute orders"
    assert runs[0] == runs[1]
    assert any(str(days[-1].date()) in e[2] for e in events)
    assert any(e[0] == "主策略预载数据" for e in events)


@pytest.mark.parametrize("model", ["rl_sector_allocator", "rl_sector_allocator_v5"])
@pytest.mark.parametrize("execution", ["close", "next_open"])
def test_rl_adapter_preserves_frozen_execution(model, execution):
    env_mod = importlib.import_module(f"models.{model}.environment")
    evaluation = importlib.import_module(f"models.{model}.evaluation")
    config = importlib.import_module(f"models.{model}.config").Config(execution=execution)
    p = object.__new__(env_mod.Panel)
    p.n = 10
    p.codes = np.array([f"881{i:03}.THS" for i in range(10)])
    p.dates = pd.bdate_range("2017-01-03", periods=25).strftime("%Y-%m-%d").to_numpy()
    p.close = np.full((25, 10), 10.)
    p.close[10:, 0] = 11.
    p.open = p.close.copy()
    p.features = np.zeros((25, 10, 35), np.float32)
    p.market = np.zeros((25, 5), np.float32)
    p.valid = np.ones_like(p.close, bool)
    p.trade = p.valid.copy()
    records, events = [], []
    for env_class in [env_mod.SectorEnv, evaluation._AcceleratedReplayEnv]:
        env = env_class(p, config, record=True)
        env._runtime_progress = lambda *args: events.append(args)
        env._runtime_label = "主策略"
        try:
            _, info = env.reset(seed=0)
            done = False
            while not done:
                _, _, done, _, info = env.step(np.zeros(11))
        finally:
            env.close()
        records.append({key: getattr(env, key) for key in ("ledger", "orders", "positions", "actions")})
    assert records[0] == records[1]
    assert any(p.dates[-1] in e[2] for e in events)


def test_job_timing_terminal_freeze_details_and_isolation(tmp_path):
    sys.path.append(str(ROOT / "可视化"))
    import backtest_job_service as service
    clock = [10.]
    with patch.object(service.time, "monotonic", lambda: clock[0]):
        job = service.BacktestJob("test", _created_mono=5.)
        callback = service._make_progress_callback(job)
        callback("读取行情", 25, "读取")
        clock[0] = 12.
        callback.with_details("主策略逐日回测", 50, "执行", current_date="2020-01-03", processed_bars=2, total_bars=3)
        clock[0] = 14.
        callback.with_details("主策略逐日回测", 75, "执行", current_date="2020-01-06", processed_bars=3, total_bars=3)
        service._set_job_state(job, status="done", stage="完成", progress=100)
        snap = job.snapshot()
        clock[0] = 100.
        assert job.snapshot() == snap
        assert snap["elapsed_seconds"] == 4
        assert snap["queue_seconds"] == 5
        assert [s["elapsed_seconds"] for s in snap["stage_timings"]] == [2, 2]
        assert snap["current_date"] == "2020-01-06"
        job.run_tag = "test"
        job.result = {"saved_paths": {"summary": str(tmp_path / "summary.json")}}
        service._persist_runtime(job)
        assert json.loads((tmp_path / "runtime_test.json").read_text(encoding="utf-8"))["elapsed_seconds"] == 4
        failed = service.BacktestJob("failed")
        service._set_job_state(failed, status="running", stage="加载")
        service._set_job_state(failed, status="failed", stage="失败")
        assert failed.snapshot()["stage_timings"][-1]["status"] == "failed"
        assert failed.current_date == ""
