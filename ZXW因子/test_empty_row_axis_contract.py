"""所有技术 bundle 的逐股真实K线轴回归；仅使用合成数据，不写生产库。"""
import ast
import importlib
import os
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent
sys.path.append(str(ROOT))
os.environ.update(ZXW_FACTOR_DEBUG_LOG='0', ZXW_CHIP_STATE_CACHE='0', ZXW_CHIP_BUNDLE_CACHE='0')
# 其他测试可能已初始化Numba；不能在同一进程中改写其启动线程数。
if 'numba' not in sys.modules:
    os.environ.setdefault('NUMBA_NUM_THREADS', '2')
from valid_bar_utils import compute_bundles_with_valid_bar
from 纯技术面因子_bundle import INDICATOR_NAMES, iter_pure_technical_factor_bundles


def generator_functions():
    path = ROOT / 'ZXW策略技术因子生成.py'
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    ns = dict(pd=pd, np=np, _stock_source_code_set={'A', 'B'},
              CLOSE_ALIGNMENT_START_DATE=pd.Timestamp('2100-01-01'),
              compute_bundles_with_valid_bar=compute_bundles_with_valid_bar,
              iter_pure_technical_factor_bundles=iter_pure_technical_factor_bundles,
              _factor_storage_name_map=lambda bundle, names: names)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and any(a.name.startswith('build_') for a in node.names):
            module = importlib.import_module(node.module)
            for alias in node.names:
                if alias.name.startswith('build_'):
                    ns[alias.asname or alias.name] = getattr(module, alias.name)
    wanted = {'_merge_bundle_output', '_align_close_dependencies', '_compute_selected_bundles_raw',
              'compute_selected_bundles', '_momentum_compute_paths'}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), ns)
    return ns


@pytest.fixture(scope='module')
def generator():
    return generator_functions()


def market(rows=1100):
    dates = pd.bdate_range('2020-01-02', periods=rows)
    x = np.arange(rows)
    rng = np.random.default_rng(218)
    close = 30 + np.cumsum(rng.normal(0, .17, rows)) + np.sin(x / 8)
    return {key: pd.DataFrame(values, index=dates, columns=['A']) for key, values in
            dict(O=close+.05*np.cos(x), H=close+.7, L=close-.7, C=close,
                 V=1e5+5000*np.sin(x/13), T=2+.5*np.cos(x/23)).items()}


def padded(frames):
    """同样的A行情嵌入更长的B日期轴，包含上市前、长短停牌和末尾空行。"""
    n = len(frames['C'])
    pos = np.arange(n)+13
    pos[200:] += 1
    pos[500:] += 40
    axis = pd.bdate_range('2019-01-02', periods=int(pos[-1])+10)
    out = {}
    for key, frame in frames.items():
        out[key] = pd.DataFrame({'A': np.nan, 'B': np.resize(frame['A'].to_numpy(), len(axis))}, index=axis)
        out[key].iloc[pos, 0] = frame['A'].to_numpy()
    return out, pos


def compare_outputs(reference, actual, positions):
    assert set(reference) == set(actual)
    for name, expected in reference.items():
        values = actual[name].iloc[positions, actual[name].columns.get_loc('A')].to_numpy(dtype=float)
        np.testing.assert_allclose(values, expected['A'].to_numpy(dtype=float), atol=1e-9, rtol=1e-9,
                                   equal_nan=True, err_msg=name)


TECHNICAL = ['macd', 'kdj', 'bottom_fishing', 'moving_average', 'rsi', 'obv',
    'hong_bottom_fishing', 'donchian_lower', 'dynamic_volatility_channel', 'v2_peak_valley_signal',
    'new_hl_ratio', 'boll_strategy', 'macd_sell', 'volume_drop', 'low_volatility',
    'total_sell_signal', 'total_sell_pair_test', 'sell_factor_volume', 'chip_structure',
    'total_buy_signal', 'tdx_bottom_alert']


@pytest.mark.parametrize('bundle', TECHNICAL)
def test_registered_technical_bundle_ignores_other_stock_empty_slots(generator, bundle):
    base = market()
    sparse, positions = padded(base)
    def run(frames):
        _, outputs = generator['compute_selected_bundles'](**frames, selected_bundles=[bundle],
            valid_bar=frames['C'].notna(), enable_bottom_cache=False)
        return {key: value for output in outputs for key, value in output['factor_dfs'].items()}
    compare_outputs(run(base), run(sparse), positions)


@pytest.mark.parametrize('indicator', INDICATOR_NAMES)
def test_every_pure_indicator_ignores_empty_slots(indicator):
    base = market(1100)
    base.pop('T')
    sparse, positions = padded(base)
    ref = next(iter_pure_technical_factor_bundles(**base, selected_indicators=[indicator]))['factor_dfs']
    actual = next(iter_pure_technical_factor_bundles(**sparse, selected_indicators=[indicator]))['factor_dfs']
    compare_outputs(ref, actual, positions)


@pytest.mark.parametrize('indicator', ['MACD', 'RSI'])
def test_distinct_adjusted_prices_follow_same_real_axis(indicator):
    base = market(320); base.pop('T')
    sparse, positions = padded(base)
    def run(frames):
        return next(iter_pure_technical_factor_bundles(**frames, selected_indicators=[indicator],
            H_adj=frames['H']*1.3, L_adj=frames['L']*1.3, C_adj=frames['C']*1.3))['factor_dfs']
    compare_outputs(run(base), run(sparse), positions)


def test_low_volatility_does_not_delete_real_zero_or_missing_volume(generator):
    base = market(320)
    expected = generator['compute_selected_bundles'](**base, selected_bundles=['low_volatility'], valid_bar=base['C'].notna())[1][0]['factor_dfs']
    base['V'].iloc[100] = 0
    base['V'].iloc[101] = np.nan
    actual = generator['compute_selected_bundles'](**base, selected_bundles=['low_volatility'], valid_bar=base['C'].notna())[1][0]['factor_dfs']
    for name in expected:
        pd.testing.assert_frame_equal(expected[name], actual[name])


def test_liquidity_skips_only_absent_bars_and_keeps_missing_input(monkeypatch):
    import 流动性因子 as liquidity
    base = market(100); sparse, positions = padded(base)
    def run(frames, missing=False):
        rows = []
        for code in frames['C']:
            for day in frames['C'].index[frames['C'][code].notna()]:
                rows.append(dict(htsc_code=code, time=day,
                    trading_value=float(frames['V'].loc[day,code]), turnover_rate=2.))
        source = pd.DataFrame(rows)
        if missing:
            day = frames['C'].index[positions[-2]]
            source.loc[source.htsc_code.eq('A') & source.time.eq(day), 'turnover_rate'] = np.nan
        monkeypatch.setattr(liquidity, '_read_source', lambda *args: source.copy())
        return liquidity.build_liquidity_factor_bundle(frames['C'], stock_codes={'A','B'},
            valid_bar=frames['C'].notna())['factor_dfs']
    ref, actual = run(base), run(sparse)
    compare_outputs(ref, actual, positions)
    missing = run(sparse, missing=True)
    assert pd.isna(missing['avg_turnover_20d'].iloc[positions[-1],0])
    assert np.isfinite(missing['avg_trading_value_20d'].iloc[positions[-1],0])
    pd.testing.assert_series_equal(actual['avg_turnover_20d']['B'], missing['avg_turnover_20d']['B'])


def test_date_state_compaction_preserves_partial_row_and_actual_dates():
    base = market(100); sparse, positions = padded(base)
    observed = sparse['C'].notna()
    sparse['C'].iloc[positions[50],0] = np.nan
    seen = []
    def calculate(**args):
        assert isinstance(args['C'].index, pd.DatetimeIndex)
        assert args['valid_bar'].all().all()
        seen.append(args['C'].copy())
        return {'state'}, [{'factor_dfs':{'seen':args['C'].notna().astype(float)}, 'factor_name_map':{'seen':'seen'}}]
    _, outputs = compute_bundles_with_valid_bar(calculate, **sparse, selected_bundles=['state'],
                                               valid_bar=observed, preserve_dates=True)
    a = next(frame['A'] for frame in seen if 'A' in frame)
    assert a.index.equals(sparse['C'].index[positions])
    assert len(a) == 100 and pd.isna(a.iloc[50])
    assert outputs[0]['factor_dfs']['seen'].iloc[positions[50],0] == 0


def test_ama_persistent_state_stops_before_damaged_real_bar(tmp_path):
    from 纯技术面因子.AMA import commit_ama_state_cache, load_ama_state_cache
    frames=market(120);frames.pop('T')
    valid=frames['C'].notna()
    frames['C'].iloc[100,0]=np.nan
    path=tmp_path/'ama.parquet'
    result=next(iter_pure_technical_factor_bundles(**frames,selected_indicators=['AMA'],
        valid_bar=valid,ama_state_cache_path=path))
    commit_ama_state_cache(path)
    states=load_ama_state_cache(path)
    assert pd.Timestamp(states['A']['last_dt']) == frames['C'].index[99]
    for output in result['factor_dfs'].values():
        assert output.iloc[100:].isna().all().all()


def test_momentum_market_path_ignores_empty_slots(generator):
    base = market(); sparse, positions = padded(base)
    def raw(**args):
        return generator['_compute_selected_bundles_raw'](**args)
    def run(frames):
        frames = {key:frame.rename(columns={'A':'881001.THS'}) for key,frame in frames.items()}
        result = compute_bundles_with_valid_bar(raw, **frames, selected_bundles=['momentum_common'],
            valid_bar=frames['C'].notna(), compact_leading=True)[1][0]['factor_dfs']
        return {key:frame.rename(columns={'881001.THS':'A'}) for key,frame in result.items()}
    compare_outputs(run(base), run(sparse), positions)
