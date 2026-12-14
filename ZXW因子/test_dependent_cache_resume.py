"""An output written before an interrupted state commit must not hide stale dependencies."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pandas as pd


def load_helper():
    tree=ast.parse(Path(__file__).with_name('ZXW策略技术因子生成.py').read_text(encoding='utf-8'))
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_extend_dependent_cache_recovery_dates')
    ns=dict(pd=pd,SECTOR_AGGREGATE_FACTOR_KEYS={'industry_pb_percentile_mcap','industry_profit_yoy_mcap'})
    exec(compile(ast.Module(body=[node],type_ignores=[]),'resume','exec'),ns)
    return ns['_extend_dependent_cache_recovery_dates']


def test_written_flags_are_recomputed_with_uncommitted_composite_states():
    f=load_helper();old=SimpleNamespace(previous_asof='2026-11-20')
    result=f({},'2026-11-23',{'five':old},{'hold':old},'2026-11-20')
    assert set(result)=={'tdx_signal_e','tdx_signal_k','tdx_signal_i','tdx_signal_r',
                         'total_buy_signal','super_strong_bottom',
                         'industry_pb_percentile_mcap','industry_profit_yoy_mcap'}
    assert set(result.values())=={pd.Timestamp('2026-11-20')}


def test_current_cache_does_not_request_same_day_recomputation():
    current=SimpleNamespace(previous_asof='2026-11-23')
    assert load_helper()({},'2026-11-23',{'five':current},{'hold':current},'2026-11-23')=={}


def test_recovery_keeps_earlier_scope_and_isolates_unaffected_families():
    original={'tdx_signal_e':pd.Timestamp('2026-11-18')}
    result=load_helper()(original,'2026-11-23',{'five':SimpleNamespace(previous_asof='2026-11-20')},{},None)
    assert result['tdx_signal_e']==pd.Timestamp('2026-11-18')
    assert 'super_strong_bottom' not in result and len(result)==4
    assert original=={'tdx_signal_e':pd.Timestamp('2026-11-18')}
