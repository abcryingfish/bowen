"""Financial calendar membership and date-aware V2 dispatch regressions."""
import ast
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from valid_bar_utils import compute_bundles_with_valid_bar
from V2信号波峰波谷 import build_v2_peak_valley_signal_bundle


def dispatcher(namespace):
    source=Path(__file__).with_name('ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='compute_selected_bundles')
    namespace.update(pd=pd,np=np,compute_bundles_with_valid_bar=compute_bundles_with_valid_bar)
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<production dispatcher>','exec'),namespace)
    return namespace['compute_selected_bundles']


@pytest.mark.parametrize('bundle,builder',[('stock_fundamental_raw','build_stock_fundamental_raw_factor_bundle'),('stock_growth_raw','build_stock_growth_raw_factor_bundle'),('stock_dividend_raw','build_stock_dividend_raw_factor_bundle')])
@pytest.mark.parametrize('planned',[['000001.SZ','000002.SZ'],['000001.SZ']])
def test_financial_planned_universe_survives_absent_recent_bars(bundle,builder,planned):
    close=pd.DataFrame({'000001.SZ':[12.]},index=pd.to_datetime(['2026-11-19']))
    saved=close.copy(deep=True);captured={}
    def capture(**kwargs):
        captured.update(kwargs)
        return {'factor_dfs':{}}
    run=dispatcher({builder:capture,'_stock_source_code_set':{'000001.SZ','000002.SZ','000003.SZ'},'_execution_plan':{'codes':planned}})
    run(close,close,close,close,close,[bundle],valid_bar=close.notna(),unadjusted_close=close)
    assert set(captured['C'].columns)==set(planned)==captured['stock_codes']
    assert captured['C'].at[close.index[0],'000001.SZ']==12.
    if '000002.SZ' in planned:assert captured['C']['000002.SZ'].isna().all()
    pd.testing.assert_frame_equal(close,saved)
    if bundle=='stock_dividend_raw':assert captured['unadjusted_close'] is close


def test_v2_dispatch_keeps_dates_for_new_and_suspended_securities():
    dates=pd.bdate_range('2025-07-31',periods=340)
    rng=np.random.default_rng(42)
    close=pd.DataFrame({code:100*np.exp(np.cumsum(rng.normal(0,.035,len(dates)))) for code in ['old','suspended','new']},index=dates)
    close.loc[dates[::17],'suspended']=np.nan
    close.loc[dates[:180],'new']=np.nan
    def raw(**kwargs):
        assert isinstance(kwargs['C'].index,pd.DatetimeIndex)
        return {'v2_peak_valley_signal'},[build_v2_peak_valley_signal_bundle(kwargs['C'])]
    run=dispatcher({'_compute_selected_bundles_raw':raw})
    _,outputs=run(close,close,close,close,close,['v2_peak_valley_signal'],valid_bar=close.notna())
    actual=outputs[0]['factor_dfs']['v2_signal_peak_valley']
    for code in close:
        real=close[code].dropna().to_frame()
        expected=build_v2_peak_valley_signal_bundle(real)['factor_dfs']['v2_signal_peak_valley'][code]
        pd.testing.assert_series_equal(actual[code].dropna(),expected,check_names=False)
    assert actual[close.isna()].isna().all().all()


@pytest.mark.parametrize('bundle', ['momentum_common', 'low_volatility', 'liquidity'])
@pytest.mark.parametrize('targets', [{'selected_stock_factor'}, None])
def test_direct_checkpoint_dispatch_preserves_selected_factor_scope(bundle, targets):
    """未选板块/旧字段的状态不能参与本轮股票状态一致性检查。"""
    close=pd.DataFrame({'000001.SZ':[12.,12.2]},index=pd.to_datetime(['2026-11-23','2026-11-24']))
    calls=[]
    def raw(**kwargs):
        assert kwargs.get('target_factor_keys') == targets
        assert isinstance(kwargs['C'].index,pd.DatetimeIndex)
        calls.append(kwargs)
        return {bundle},[{'bundle_id':bundle,'factor_dfs':{},'factor_name_map':{}}]
    run=dispatcher({'_compute_selected_bundles_raw':raw,
        '_daily_checkpoint_caches':{bundle:{}},'_stock_source_code_set':{'000001.SZ'},
        '_momentum_compute_paths':lambda selected:(True,False),
        '_merge_bundle_output':lambda output,frames,names:None})
    run(close,close,close,close,close,[bundle],valid_bar=close.notna(),target_factor_keys=targets)
    assert len(calls)==1
