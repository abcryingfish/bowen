"""财务/风格横截面不因插入空日期或技术停牌槽改变已有日结果。"""
import importlib
import inspect
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
CASES = [
 ('股票成长标准化因子','build_growth_normalized_factor_bundle'),
 ('股票红利标准化因子','build_dividend_normalized_factor_bundle'),
 ('股票价值标准化因子','build_value_normalized_factor_bundle'),
 ('股票纯市值风格评分','build_size_style_score_bundle'),
 ('股票动量风格评分','build_momentum_style_score_bundle'),
 ('股票低波风格评分','build_low_volatility_style_score_bundle'),
 ('股票流动性综合评分','build_liquidity_composite_score_bundle'),
 ('股票价值模型综合评分','build_value_model_composite_score'),
 ('股票成长行业标准化因子','build_growth_industry_normalized_factor_bundle'),
 ('股票成长多板块标准化因子','build_growth_multi_board_normalized_factor_bundle'),
 ('股票价值模型行业标准化评分','build_value_model_industry_normalized_score'),
 ('股票价值模型多板块标准化评分','build_value_model_multi_board_normalized_score'),
]


@pytest.mark.parametrize('module_name,function_name', CASES)
def test_cross_section_only_uses_own_observation_date(module_name,function_name):
    module=importlib.import_module(module_name)
    fn=getattr(module,function_name)
    codes=[f'{i+1:06d}.SZ' for i in range(120)]
    dates=pd.to_datetime(['2026-11-02','2026-11-06'])
    template=pd.DataFrame(np.tile(np.linspace(.05,.95,120),(2,1)),index=dates,columns=codes)
    keys=set()
    for mapping in ['RAW_FACTOR_NAME_MAP','SOURCE_FACTOR_NAME_MAP','INPUT_FACTOR_NAME_MAP']:
        keys.update(getattr(module,mapping,{}).values())
    frames={key:template.copy() for key in keys}
    if 'max_drawdown_60d' in frames:
        frames['max_drawdown_60d'] *= -1
    def run(index):
        frame=template.reindex(index)
        params={}
        for name,p in inspect.signature(fn).parameters.items():
            if name in {'raw_factor_dfs','factor_frames','percentile_factor_dfs'}:
                params[name]={key:value.reindex(index) for key,value in frames.items()}
            elif name in {'ln_free_float_market_value','momentum_12_1','momentum_6_1'}:
                params[name]=frame
            elif name=='valid_bar':
                params[name]=frame.notna()
            elif name=='industry_frame':
                params[name]=pd.DataFrame('行业甲',index=index,columns=codes)
            elif name=='memberships':
                params[name]=pd.DataFrame([dict(time=day,stock_code=code,board_code='885001') for day in index for code in codes])
            elif p.default is inspect.Parameter.empty:
                raise AssertionError(name)
        return fn(**params)['factor_dfs']
    expected=run(dates)
    actual=run(pd.bdate_range(dates[0],dates[-1]))
    assert set(expected)==set(actual)
    for key in expected:
        pd.testing.assert_frame_equal(expected[key],actual[key].reindex(index=dates),check_exact=True)
        assert expected[key].notna().any().any(), key


def test_stock_momentum_style_respects_approved_universe(tmp_path):
    module = importlib.import_module('股票动量风格评分')
    day = pd.Timestamp('2026-12-09')
    codes = ['000001.SZ', '000002.SZ', '301661.SZ']
    approved = codes[:2]
    signal = tmp_path / 'signal'
    market = tmp_path / 'market'
    for factor_key, values in [
        ('pure_momentum_252d', [1.0, 2.0, 1000.0]),
        ('pure_momentum', [1.0, 2.0, 1000.0]),
    ]:
        folder = signal / f'factor={factor_key}/year=2026/month=12'
        folder.mkdir(parents=True)
        pd.DataFrame({'time': [day] * len(codes), 'htsc_code': codes, 'value': values}).to_parquet(
            folder / 'merged.parquet', index=False
        )
    folder = market / 'year=2026/month=12'
    folder.mkdir(parents=True)
    pd.DataFrame({'time': [day] * len(codes), 'htsc_code': codes, 'close': [10.0] * len(codes)}).to_parquet(
        folder / 'merged.parquet', index=False
    )

    result = module.build_stock_momentum_style_bundle(
        signal_base_dir=signal,
        market_base_dir=market,
        start_date=day,
        end_date=day,
        min_valid_count=1,
        target_codes=approved,
    )
    score = result['factor_dfs']['momentum_style_score']
    assert list(score.columns) == approved
    assert score.loc[day, '000001.SZ'] < score.loc[day, '000002.SZ']
