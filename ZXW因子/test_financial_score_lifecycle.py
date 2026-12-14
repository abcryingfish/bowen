"""Financial comparison membership changes on the verified effective date only."""
from pathlib import Path
import importlib.util
import numpy as np
import pandas as pd
import pytest

MODULES = [
    ('股票成长标准化因子', 'build_growth_normalized_factor_bundle', 'market'),
    ('股票成长行业标准化因子', 'build_growth_industry_normalized_factor_bundle', 'industry'),
    ('股票成长多板块标准化因子', 'build_growth_multi_board_normalized_factor_bundle', 'board'),
    ('股票红利标准化因子', 'build_dividend_normalized_factor_bundle', 'market'),
]


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).parent/f'{name}.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def calculate(module, function, kind, raw):
    template=next(iter(raw.values()))
    if kind=='market':
        return getattr(module,function)(raw,min_valid_count=2)['factor_dfs']
    if kind=='industry':
        industries=pd.DataFrame('881001.THS',index=template.index,columns=template.columns)
        return getattr(module,function)(raw,industries,min_industry_count=2)['factor_dfs']
    memberships=pd.DataFrame([(day,code,'885001') for day in template.index for code in template.columns],
                             columns=['time','stock_code','board_code'])
    return getattr(module,function)(raw,memberships,min_board_count=2)['factor_dfs']


@pytest.mark.parametrize('name,function,kind',MODULES)
@pytest.mark.parametrize('code,effective',[('688496.SH','2026-09-11'),('002717.SZ','2026-10-13'),('002731.SZ','2026-11-13'),('600636.SH','2026-06-29'),('000004.SZ','2026-07-14')])
def test_effective_exit_changes_peer_ranks_without_rewriting_prior_date(name,function,kind,code,effective):
    module=load(name)
    dates=pd.DatetimeIndex([pd.Timestamp(effective)-pd.Timedelta(days=1),pd.Timestamp(effective)])
    peers=['000001.SZ','000002.SZ','000005.SZ','600000.SH']
    columns=peers+[code]
    raw={key:pd.DataFrame(np.tile(np.arange(1.,6.),(2,1)),index=dates,columns=columns)
         for key in module.RAW_FACTOR_NAME_MAP.values()}
    original={key:frame.copy() for key,frame in raw.items()}
    actual=calculate(module,function,kind,raw)
    if kind=='board' and pd.Timestamp(effective)<pd.Timestamp('2026-07-15'):
        assert all(frame.isna().all().all() for frame in actual.values())
        later={key:frame.iloc[[1]].set_axis(pd.to_datetime(['2026-07-16'])) for key,frame in raw.items()}
        actual_later=calculate(module,function,kind,later)
        expected_later=calculate(module,function,kind,{key:frame[peers] for key,frame in later.items()})
        for key,frame in actual_later.items():
            pd.testing.assert_frame_equal(frame[peers],expected_later[key])
            assert frame[code].isna().all()
        return
    # Independent membership reference: physically omit the exited stock on day 2.
    expected_after=calculate(module,function,kind,{key:frame.loc[[dates[1]],peers] for key,frame in raw.items()})
    # Rename only the test security to an ordinary name to obtain pre-exit full membership.
    before_raw={key:frame.loc[[dates[0]]].rename(columns={code:'009999.SZ'}) for key,frame in raw.items()}
    expected_before=calculate(module,function,kind,before_raw)
    assert any(frame.loc[dates[1],peers].notna().any() for frame in actual.values())
    for key,frame in actual.items():
        pd.testing.assert_series_equal(frame.loc[dates[1],peers],expected_after[key].loc[dates[1],peers])
        pd.testing.assert_series_equal(frame.loc[dates[0],peers],expected_before[key].loc[dates[0],peers])
        assert pd.isna(frame.loc[dates[1],code])
    for key in raw:
        pd.testing.assert_frame_equal(raw[key],original[key])


@pytest.mark.parametrize('name,function,kind',MODULES)
def test_ordinary_suspension_is_not_inferred_from_missing_bars(name,function,kind):
    module=load(name)
    # Financial-only input: there is deliberately no K-line table or trading-day flag.
    raw={key:pd.DataFrame([[1.,2.,3.]],index=pd.to_datetime(['2026-11-18']),
                         columns=['000001.SZ','000002.SZ','000005.SZ'])
         for key in module.RAW_FACTOR_NAME_MAP.values()}
    actual=calculate(module,function,kind,raw)
    assert any(frame['000005.SZ'].notna().any() for frame in actual.values())
