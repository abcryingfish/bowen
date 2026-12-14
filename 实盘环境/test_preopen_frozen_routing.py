"""普通盘后入口必须使用当天冻结输入，更新后的股本只供次日使用。"""
from pathlib import Path
from types import SimpleNamespace
import copy
import importlib.util
import json
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "实盘环境/实时因子"))
sys.path.append(str(ROOT / "ZXW因子"))
spec = importlib.util.spec_from_file_location(
    "preopen_frozen_routing_test", ROOT / "实盘环境/实时因子/盘前状态准备.py")
prep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prep)


@pytest.fixture
def frozen_case(tmp_path, monkeypatch):
    dates = pd.bdate_range(end="2026-11-19", periods=40)
    prices = 20 + np.sin(np.arange(40) / 3)
    old_daily = pd.DataFrame(dict(htsc_code="TEST", time=dates, open=prices,
        high=prices + .3, low=prices - .3, close=prices, volume=1000., adj_factor=1.))
    old_equity = pd.DataFrame(dict(htsc_code="TEST", time=dates, close=prices,
        turnover_rate=1., floating_market_val=prices * 100000))
    state = prep.build_states(old_daily, old_equity, "2026-11-19", {"TEST": np.zeros(4)})[0]
    row = pd.DataFrame(dict(htsc_code=["TEST"], time=pd.to_datetime(["2026-11-20"]),
        open=[20.], high=[20.5], low=[19.5], close=[20.2], volume=[1000.], adj_factor=[1.]))
    # 同成交量，盘后流通股本翻倍，不能用其0.5%换手率推进当天状态。
    equity_row = pd.DataFrame(dict(htsc_code=["TEST"], time=row.time, close=[20.2],
        turnover_rate=[.5], floating_market_val=[4040000.]))
    evidence = dict(formula_version=prep.FACTOR_FORMULA_VERSION, trading_day="2026-11-20",
        evidence="live_qmt_query", errors={}, records={"TEST": {"factor": 1., "source_hash": "test"}})
    frozen = tmp_path / "quote_adjustment_2026-11-20.json"
    frozen.write_text(json.dumps(evidence), encoding="utf-8")
    monkeypatch.setattr(prep, "_accepted_close_replay", lambda *_: None)
    return SimpleNamespace(state=state, row=row, equity_row=equity_row,
        daily=pd.concat([old_daily, row], ignore_index=True),
        equity=pd.concat([old_equity, equity_row], ignore_index=True),
        frozen=frozen, evidence=evidence, state_db=tmp_path / "state.sqlite")


def test_prepare_forwards_frozen_reference_without_lineage_marker(frozen_case):
    c = frozen_case
    expected = copy.deepcopy(c.state)
    prep.update_states_incremental({"TEST": expected}, c.row, c.equity_row,
        close_reference_db=c.state_db)
    actual = prep.prepare_states({"TEST": c.state}, c.daily, c.equity,
        target_date="2026-11-20", close_reference_db=c.state_db)["TEST"]
    np.testing.assert_array_equal(actual.chip, expected.chip)
    np.testing.assert_array_equal(actual.recent_abs_concentration, expected.recent_abs_concentration)
    assert actual.float_shares == 200000.
    assert actual.state_date == "2026-11-20"


@pytest.mark.parametrize("evidence_problem", [None, "missing", "version", "date", "codes"])
def test_main_ordinary_incremental_requires_frozen_input(frozen_case, monkeypatch, evidence_problem):
    c = frozen_case
    expected = copy.deepcopy(c.state)
    prep.update_states_incremental({"TEST": expected}, c.row, c.equity_row,
        close_reference_db=c.state_db)
    c.state_db.touch()
    manifest = c.state_db.with_suffix(".input_sources.json")
    original_manifest = json.dumps({"asof": "2026-11-19", "files": {}})
    manifest.write_text(original_manifest, encoding="utf-8")
    if evidence_problem == "missing":
        c.frozen.unlink()
    elif evidence_problem:
        if evidence_problem == "version":
            c.evidence["formula_version"] = "incompatible_test_version"
        elif evidence_problem == "date":
            c.evidence["trading_day"] = "2026-11-19"
        else:
            c.evidence["records"] = {}
        c.frozen.write_text(json.dumps(c.evidence), encoding="utf-8")
    args = SimpleNamespace(state_db=str(c.state_db), state_date="2026-11-20",
        trading_day="2026-11-23", history_days=1300, inherit_live_state="",
        repair_history_prices=False, daily_dir=str(c.state_db.parent / "daily"),
        equity_dir=str(c.state_db.parent / "equity"), adj_factor_dir=str(c.state_db.parent / "adj"))
    monkeypatch.setattr(prep, "parse_args", lambda: args)
    monkeypatch.setattr(prep, "_configure_utf8_console", lambda: None)
    monkeypatch.setattr(prep, "load_runtime_states", lambda _: {"TEST": c.state})
    monkeypatch.setattr(prep, "inspect_source_revisions", lambda *_: ({"files": {}}, False))
    monkeypatch.setattr(prep, "_history_price_repair_required", lambda _: False)
    monkeypatch.setattr(prep, "_read_recent_daily", lambda *_: c.daily)
    monkeypatch.setattr(prep, "_read_recent_equity", lambda *_: c.equity)
    monkeypatch.setattr(prep, "_read_recent_adj_factors", lambda *_, **__: pd.DataFrame())
    monkeypatch.setattr(prep, "apply_backward_adjustment", lambda daily, _: daily)
    monkeypatch.setattr(prep, "read_effective_adjustments", lambda *_, **__: {
        "records": {}, "errors": {}, "source_files": {}})
    monkeypatch.setattr(prep, "bind_effective_adjustments", lambda *_, **__: None)
    saved = []
    monkeypatch.setattr(prep, "persist_prepared_states", lambda path, states, **kw: saved.append(states) or len(states))
    monkeypatch.setattr(prep, "save_hong_preparation", lambda *_, **__: None)
    if evidence_problem:
        with pytest.raises(ValueError, match="冻结|复权证据"):
            prep.main()
        assert not saved
        assert manifest.read_text(encoding="utf-8") == original_manifest
        assert c.state.state_date == "2026-11-19"
    else:
        prep.main()
        assert len(saved) == 1
        actual = saved[0]["TEST"]
        np.testing.assert_array_equal(actual.chip, expected.chip)
        np.testing.assert_array_equal(actual.recent_abs_concentration, expected.recent_abs_concentration)
        assert actual.float_shares == 200000.
        assert actual.state_date == "2026-11-20"
