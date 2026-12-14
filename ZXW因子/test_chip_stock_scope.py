"""真实个股筹码的列边界不得在全市场合并时重新扩张。"""
import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ZXW因子.valid_bar_utils import compute_bundles_with_valid_bar


def test_direct_chip_signals_plan_only_stocks_but_price_signal_keeps_market_scope():
    source = Path(__file__).with_name('ZXW策略技术因子生成.py')
    tree = ast.parse(source.read_text(encoding='utf-8-sig'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_build_factor_scope_execution_plans')
    declaration = next(n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'STOCK_ONLY_FACTOR_KEYS' for t in n.targets))
    ns = dict(pd=pd, STOCK_ONLY_FACTOR_KEYS=ast.literal_eval(declaration.value), SECTOR_ONLY_MARKET_FACTOR_KEYS=set(), THS_ONLY_FACTOR_KEYS=set())
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), ns)
    keys = ['tdx_signal_a', 'tdx_signal_b', 'tdx_signal_e']
    plan = pd.DataFrame([dict(factor_en=k, status='stale', plan_start='2026-11-18', plan_end='2026-11-18') for k in keys])
    stock, index, etf = '600519.SH', '000001.SH', '510300.SH'
    result = ns[node.name](factor_plan_df=plan, bundle_factor_catalog={'tdx_bottom_alert': {k:k for k in keys}},
                          selected_bundles=['tdx_bottom_alert'], standard_market_codes={stock,index,etf},
                          stock_codes={stock}, sector_codes=set(), factor_lookback_days={}, buffer_days=0)
    scopes = {k:set(item['codes']) for item in result for k in item['target_keys']}
    assert scopes['tdx_signal_a'] == scopes['tdx_signal_b'] == {stock}
    assert scopes['tdx_signal_e'] == {stock,index,etf}


@pytest.mark.parametrize("with_gap", [False, True])
@pytest.mark.parametrize("stock_present", [False, True])
def test_chip_columns_remain_stock_only_after_real_bar_merge(with_gap, stock_present):
    source = Path(__file__).with_name("ZXW策略技术因子生成.py")
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name in {"_merge_bundle_output", "_compute_selected_bundles_raw"}]
    stock = "600519.SH"
    columns = ([stock] if stock_present else []) + ["000001.SH", "510300.SH"]
    frame = pd.DataFrame(10.0, index=pd.bdate_range("2026-11-02", periods=5), columns=columns)
    valid = pd.DataFrame(True, index=frame.index, columns=columns)
    if with_gap:
        valid.iloc[2, 0] = False
        frame.iloc[2, 0] = np.nan
    seen = []

    def chip(**inputs):
        seen.append(list(inputs["C"].columns))
        return {"factor_dfs": {"cost_50_test": inputs["C"].copy()},
                "factor_name_map": {"test": "cost_50_test"}}

    namespace = {"pd": pd, "np": np, "_stock_source_code_set": {stock},
                 "build_chip_structure_factor_bundle": chip,
                 "_align_close_dependencies": lambda *args, **kwargs: None}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    _, bundles = compute_bundles_with_valid_bar(namespace["_compute_selected_bundles_raw"],
        O=frame, H=frame, L=frame, C=frame, V=frame, T=None,
        selected_bundles=["chip_structure"], valid_bar=valid)
    result = bundles[0]["factor_dfs"]["cost_50_test"]
    assert list(result.columns) == ([stock] if stock_present else [])
    assert all(set(cols) <= {stock} for cols in seen)
