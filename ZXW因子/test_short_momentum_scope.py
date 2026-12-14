"""直接执行主脚本的后处理编排函数，验证因子、证券与日期限制。"""
from pathlib import Path
import ast

import pytest


@pytest.fixture
def runner():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py")
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_stock_momentum_updates")
    namespace = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
    return namespace["_run_stock_momentum_updates"]


def invoke(runner, **overrides):
    calls = []
    arguments = dict(builders={field: (field, lambda _field=field, **kw: calls.append((_field, kw)))
                              for field in ("stock_momentum_5d", "stock_momentum_20d")},
                     explicit_bundles=None, target_factors=None, target_codes=None,
                     stock_codes={"000001.SZ", "600000.SH"}, repair_start=None,
                     default_start="2016-01-01", end_date="2026-11-13",
                     incremental_start=lambda folder, end: "2026-11-01")
    arguments.update(overrides)
    rebuilt = runner(**arguments)
    assert rebuilt == {field for field, _ in calls}
    return calls


@pytest.mark.parametrize("overrides", [
    {"explicit_bundles": ["rsi"]}, {"target_factors": ["r_condition"]},
    {"target_codes": ["000001.SH"]}, {"target_codes": []}, {"target_factors": []},
])
def test_unrelated_or_empty_subset_never_rebuilds_market(runner, overrides):
    assert invoke(runner, **overrides) == []


def test_full_daily_run_preserves_both_hooks(runner):
    calls = invoke(runner)
    assert len(calls) == 2
    assert all(kw == dict(start_date="2026-11-01", end_date="2026-11-13") for _, kw in calls)


def test_full_date_repair_does_not_skip_current_factors(runner):
    calls = invoke(runner, repair_start="2010-01-01", incremental_start=lambda *args: None)
    assert len(calls) == 2
    assert all(kw["start_date"] == "2010-01-01" for _, kw in calls)


@pytest.mark.parametrize("name", ["stock_momentum_5d", "股票5日动量"])
def test_explicit_factor_and_code_repair_stays_scoped(runner, name):
    calls = invoke(runner, target_factors=[name], target_codes=["000001.sz", "000001.SH"],
                   repair_start="2020-01-06", incremental_start=lambda *args: None)
    assert calls == [("stock_momentum_5d", dict(start_date="2020-01-06", end_date="2026-11-13", target_codes=["000001.SZ"]))]


def test_code_only_run_does_not_use_market_watermark(runner):
    calls = invoke(runner, target_codes=["600000.SH"], incremental_start=lambda *args: None)
    assert len(calls) == 2
    assert all(kw["target_codes"] == ["600000.SH"] and kw["start_date"] == "2016-01-01" for _, kw in calls)


def test_current_full_daily_skips_both(runner):
    assert invoke(runner, incremental_start=lambda *args: None) == []
