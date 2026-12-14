from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd


REALTIME_DIR = Path(__file__).resolve().parent / "实时因子"
sys.path.insert(0, str(REALTIME_DIR))

from realtime_factor_core import (  # noqa: E402
    CodeRuntimeState,
    RealtimeFactorEngine,
    SIGNAL_NAMES,
    _FastSignalComponentCache,
    _HistoricalFrameCache,
    default_fast_signal_provider_factory,
    _frame_for_codes,
    append_signal_events,
    elapsed_trading_ratio,
    ensure_signal_schema,
)


class RealtimeFactorCoreTest(unittest.TestCase):
    @staticmethod
    def _cache_states() -> dict[str, CodeRuntimeState]:
        return {
            "000001.SZ": CodeRuntimeState(
                htsc_code="000001.SZ", state_date="2026-07-16",
                history_dates=["2026-07-15", "2026-07-16"],
                open_history=np.array([10.0, 11.0]), high_history=np.array([10.5, 11.5]),
                low_history=np.array([9.5, 10.5]), close_history=np.array([10.0, 11.0]),
                volume_history=np.array([100.0, 110.0]), float_shares=1_000_000.0,
                last_adj_factor=2.0,
                quote_adj_factor=2.0, quote_adj_day="2026-07-17", quote_adj_source_hash="test_verified",
            ),
            "000002.SZ": CodeRuntimeState(
                htsc_code="000002.SZ", state_date="2026-07-16",
                history_dates=["2026-07-16"],
                open_history=np.array([20.0]), high_history=np.array([20.5]),
                low_history=np.array([19.5]), close_history=np.array([20.0]),
                volume_history=np.array([200.0]), float_shares=1_000_000.0,
                quote_adj_factor=1.0, quote_adj_day="2026-07-17", quote_adj_source_hash="test_verified",
            ),
        }

    def test_historical_frame_cache_updates_today_without_rebuilding_history(self) -> None:
        states = self._cache_states()
        cache = _HistoricalFrameCache()
        quotes1 = {
            "000001.SZ": {"last_price": 12.0, "open": 11.5, "high": 12.5, "low": 11.0},
            "000002.SZ": {"last_price": 21.0, "open": 20.5, "high": 21.5, "low": 20.0},
        }
        first = cache.get_frames(states, quotes1, ["000002.SZ", "000001.SZ"])
        old_history = first["close"].drop(index="TODAY").copy()
        today1 = first["close"].loc["TODAY"].copy()
        quotes2 = {
            "000001.SZ": {"last_price": 13.0, "open": 12.5, "high": 13.5, "low": 12.0},
            "000002.SZ": {"last_price": 22.0, "open": 21.5, "high": 22.5, "low": 21.0},
        }
        second = cache.get_frames(states, quotes2, ["000001.SZ", "000002.SZ"])
        self.assertIs(first["close"], second["close"])
        np.testing.assert_array_equal(second["close"].drop(index="TODAY"), old_history)
        self.assertNotEqual(today1.to_dict(), second["close"].loc["TODAY"].to_dict())
        self.assertEqual(second["close"].loc["TODAY", "000001.SZ"], 26.0)
        cache.clear()
        self.assertEqual(cache._frames, {})

    def test_retained_columns_match_cold_frames_on_exit_return_and_axis_change(self) -> None:
        states = self._cache_states()
        first, second = states
        quotes = {code: dict(open=12., high=13., low=11., last_price=12.) for code in states}
        cache = _HistoricalFrameCache()
        cache.retain_inactive_columns = True
        for active, expected_generation in [
            ([first, second], 1), ([first], 1), ([first, second], 1),
            ([second], 2),  # 只有 first 覆盖较早的历史日期。
        ]:
            quotes[second]["last_price"] += 0.1
            current = {code: quotes[code] for code in active}
            frames = cache.get_frames(states, current, active)
            self.assertEqual(cache.generation, expected_generation)
            for field, frame in frames.items():
                pd.testing.assert_frame_equal(frame.loc[:, active],
                                              _frame_for_codes(states, current, active, field))

    def test_retained_columns_invalidate_on_changed_adjustment(self) -> None:
        states = self._cache_states()
        first, second = states
        quotes = {code: dict(open=12., high=13., low=11., last_price=12.) for code in states}
        cache = _HistoricalFrameCache()
        cache.retain_inactive_columns = True
        cache.get_frames(states, quotes, [first, second])
        cache.get_frames(states, {first: quotes[first]}, [first])
        states[second].quote_adj_factor = 3.
        frames = cache.get_frames(states, quotes, [first, second])
        self.assertEqual(cache.generation, 2)
        self.assertEqual(frames["close"].loc["TODAY", second], 36.)

    def test_engine_release_memory_clears_session_states_and_caches(self) -> None:
        states = self._cache_states()
        engine = RealtimeFactorEngine(
            code_order=list(states),
            fast_signal_provider=lambda quotes: {},
            chip_provider=lambda codes, quotes, now: {},
            sell_volume_provider=lambda codes, quotes: {},
            states=states,
        )
        engine._frame_cache.get_frames(states, {
            code: {"last_price": 1.0, "open": 1.0, "high": 1.0, "low": 1.0}
            for code in states
        }, list(states))
        engine._fast_components._entries["000001.SZ"] = {"mac_total": 1.0}
        engine._fast_components._bar_counts["000001.SZ"] = (("2026-07-16", 2), 3)
        engine.release_memory()
        self.assertEqual(states, {})
        self.assertEqual(engine.code_order, [])
        self.assertEqual(engine._frame_cache._frames, {})
        self.assertEqual(engine._fast_components._entries, {})
        self.assertEqual(engine._fast_components._bar_counts, {})

    def test_fast_component_cache_recomputes_only_changed_stock(self) -> None:
        states = self._cache_states()
        frame_cache = _HistoricalFrameCache()
        component_cache = _FastSignalComponentCache()
        calls = []

        def fake_macd(**kwargs):
            calls.append(("macd", tuple(kwargs["C"].columns)))
            return {"factor_dfs": {"mac_total": pd.DataFrame(1.0, index=kwargs["C"].index, columns=kwargs["C"].columns)}}

        def fake_kdj(**kwargs):
            calls.append(("kdj", tuple(kwargs["C"].columns)))
            frame = kwargs["C"]
            return {"factor_dfs": {
                "r_condition": pd.DataFrame(True, index=frame.index, columns=frame.columns),
                "j_overbought_factor": pd.DataFrame(True, index=frame.index, columns=frame.columns),
            }}

        def fake_bottom(**kwargs):
            calls.append(("bottom", tuple(kwargs["C"].columns)))
            frame = kwargs["C"]
            return {"factor_dfs": {
                "bottom_fishing_score": pd.DataFrame(1.0, index=frame.index, columns=frame.columns),
                "kline_bottom": pd.DataFrame(1.0, index=frame.index, columns=frame.columns),
                "top_escape_score": pd.DataFrame(1.0, index=frame.index, columns=frame.columns),
            }}

        def fake_ma(**kwargs):
            calls.append(("ma", tuple(kwargs["C"].columns)))
            frame = kwargs["C"]
            return {"factor_dfs": {"ma_class_zxw": pd.DataFrame(1.0, index=frame.index, columns=frame.columns)}}

        quotes = {
            code: {"htsc_code": code, "last_price": price, "open": price,
                   "high": price, "low": price}
            for code, price in (("000001.SZ", 12.0), ("000002.SZ", 21.0))
        }
        quotes_changed = {**quotes, "000001.SZ": {**quotes["000001.SZ"], "last_price": 13.0}}
        provider = default_fast_signal_provider_factory(
            states, SIGNAL_NAMES, frame_cache=frame_cache, component_cache=component_cache
        )
        with patch("realtime_factor_core.build_d_class_factor_bundle", fake_macd), \
             patch("realtime_factor_core.build_kdj_factor_bundle", fake_kdj), \
             patch("realtime_factor_core.build_bottom_fishing_factor_bundle", fake_bottom), \
             patch("realtime_factor_core.build_ma_class_zxw_bundle", fake_ma):
            first = provider(list(quotes.values()))
            calls.clear()
            second = provider(list(quotes_changed.values()))

        self.assertEqual(first, second)
        self.assertEqual(calls, [("macd", ("000001.SZ",)), ("kdj", ("000001.SZ",)),
                                 ("bottom", ("000001.SZ",)), ("ma", ("000001.SZ",))])
    def test_frame_aligns_codes_with_different_history_lengths_by_date(self) -> None:
        long_state = CodeRuntimeState(
            htsc_code="000001.SZ", state_date="2026-07-16",
            history_dates=["2026-07-15", "2026-07-16"],
            open_history=np.array([10.0, 11.0]), high_history=np.array([10.0, 11.0]),
            low_history=np.array([10.0, 11.0]), close_history=np.array([10.0, 11.0]),
            volume_history=np.array([100.0, 110.0]), float_shares=1_000_000.0,
            quote_adj_factor=1.0, quote_adj_day="2026-07-17", quote_adj_source_hash="test_verified",
        )
        short_state = CodeRuntimeState(
            htsc_code="300614.SZ", state_date="2026-07-16",
            history_dates=["2026-07-16"],
            open_history=np.array([20.0]), high_history=np.array([20.0]),
            low_history=np.array([20.0]), close_history=np.array([20.0]),
            volume_history=np.array([200.0]), float_shares=1_000_000.0,
            quote_adj_factor=1.0, quote_adj_day="2026-07-17", quote_adj_source_hash="test_verified",
        )

        frame = _frame_for_codes(
            {"000001.SZ": long_state, "300614.SZ": short_state},
            {
                "000001.SZ": {"last_price": 12.0},
                "300614.SZ": {"last_price": 21.0},
            },
            ["000001.SZ", "300614.SZ"],
            "close",
        )

        self.assertEqual(frame.index.tolist(), ["2026-07-15", "2026-07-16", "TODAY"])
        self.assertTrue(np.isnan(frame.loc["2026-07-15", "300614.SZ"]))
        self.assertEqual(frame.loc["TODAY", "300614.SZ"], 21.0)

    def test_current_realtime_price_uses_verified_today_adjustment_factor(self) -> None:
        state = CodeRuntimeState(
            htsc_code="000001.SZ", state_date="2026-07-16", history_dates=["2026-07-16"],
            open_history=np.array([20.0]), high_history=np.array([22.0]), low_history=np.array([19.0]),
            close_history=np.array([21.0]), volume_history=np.array([100.0]), float_shares=1_000_000.0,
            last_adj_factor=2.0, last_adj_factor_date="2026-07-16",
            quote_adj_factor=2.0, quote_adj_day="2026-07-17", quote_adj_source_hash="test_verified",
        )
        frame = _frame_for_codes(
            {"000001.SZ": state},
            {"000001.SZ": {"last_price": 11.0}},
            ["000001.SZ"],
            "close",
        )
        self.assertEqual(frame.iloc[-1, 0], 22.0)

    def test_elapsed_trading_ratio_skips_lunch_break(self) -> None:
        self.assertAlmostEqual(elapsed_trading_ratio(datetime(2026, 6, 15, 9, 30)), 1 / 240)
        self.assertAlmostEqual(elapsed_trading_ratio(datetime(2026, 6, 15, 10, 30)), 60 / 240)
        self.assertAlmostEqual(elapsed_trading_ratio(datetime(2026, 6, 15, 12, 0)), 120 / 240)
        self.assertAlmostEqual(elapsed_trading_ratio(datetime(2026, 6, 15, 14, 0)), 180 / 240)
        self.assertAlmostEqual(elapsed_trading_ratio(datetime(2026, 6, 15, 15, 30)), 1.0)

    def test_signal_events_append_repeated_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "signals.sqlite"
            ensure_signal_schema(db_path)
            event = {
                "trading_day": "2026-06-15",
                "calc_round_id": 1,
                "signal_time": "2026-06-15 10:00:00",
                "source_tick_ts": "2026-06-15 10:00:00",
                "htsc_code": "000001.SZ",
                "signal_name": "total_buy_signal",
                "signal_value": 1.0,
                "last_price": 10.0,
                "volume": 1000.0,
                "turnover_estimate": 0.02,
                "turnover_method": "linear_time_scaled",
                "is_estimated": 1,
                "calc_elapsed_ms": 12.5,
            }
            append_signal_events(db_path, [event, dict(event, calc_round_id=2)])

            conn = sqlite3.connect(db_path)
            try:
                count = conn.execute("SELECT COUNT(*) FROM signal_events").fetchone()[0]
                rounds = [
                    row[0]
                    for row in conn.execute(
                        "SELECT calc_round_id FROM signal_events ORDER BY id"
                    ).fetchall()
                ]
            finally:
                conn.close()

            self.assertEqual(count, 2)
            self.assertEqual(rounds, [1, 2])

    def test_expensive_chip_step_is_skipped_when_fast_conditions_fail(self) -> None:
        engine = RealtimeFactorEngine(
            code_order=["000001.SZ", "000002.SZ"],
            fast_signal_provider=lambda quotes: {
                "000001.SZ": {
                    "total_buy_base": False,
                    "tdx_base": False,
                    "sell_base": False,
                },
                "000002.SZ": {
                    "total_buy_base": False,
                    "tdx_base": False,
                    "sell_base": False,
                },
            },
            chip_provider=lambda codes, quotes, now: (_ for _ in ()).throw(
                AssertionError("chip provider should not be called")
            ),
            sell_volume_provider=lambda codes, quotes: {},
        )

        signals, stats = engine.evaluate_round(
            quotes=[
                {
                    "htsc_code": "000001.SZ",
                    "ts": "2026-06-15 10:00:00",
                    "last_price": 10.0,
                    "open": 9.8,
                    "high": 10.2,
                    "low": 9.7,
                    "volume": 1000.0,
                },
                {
                    "htsc_code": "000002.SZ",
                    "ts": "2026-06-15 10:00:00",
                    "last_price": 8.0,
                    "open": 8.1,
                    "high": 8.2,
                    "low": 7.9,
                    "volume": 900.0,
                },
            ],
            now=datetime(2026, 6, 15, 10, 0),
        )

        self.assertEqual(signals, [])
        self.assertEqual(stats["chip_candidate_count"], 0)


if __name__ == "__main__":
    unittest.main()
