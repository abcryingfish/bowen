"""已知股本时点不倒退；同一期更正仅从可得日使用。"""
import importlib.util
from pathlib import Path
import pandas as pd

ROOT=Path(__file__).resolve().parent

def load(name):
    spec=importlib.util.spec_from_file_location('tested_'+name,ROOT/(name+'.py'))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def inputs():
    capital=pd.DataFrame([
        ['A','2026-06-01','2026-06-01',200.,100.,80.],
        ['A','2026-07-01','2026-06-23',400.,200.,160.],
        ['A','2026-06-30','2026-07-01',220.,110.,90.],
        ['A','2026-06-30','2026-08-25',220.,110.,90.],
        ['A','2026-07-01','2026-09-01',420.,210.,170.],
    ],columns=['htsc_code','report_date','announce_date','total_capital','circulating_capital','freeFloatCapital'])
    for c in ['report_date','announce_date']:capital[c]=pd.to_datetime(capital[c])
    days=pd.DataFrame({'htsc_code':['A']*5,'time':pd.to_datetime(['2026-06-25','2026-07-01','2026-08-25','2026-08-31','2026-09-01']),
                       'open':10.,'high':10.,'low':10.,'close':10.,'volume':20.,'value':200.})
    return days,capital

def test_turnover_keeps_latest_known_effective_state():
    days,capital=inputs()
    actual=load('获得股票日频换手率').calculate_turnover_frame(days,capital)
    assert actual.circulating_capital.tolist()==[100.,200.,200.,200.,210.]
    assert actual.freeFloatCapital.tolist()==[80.,160.,160.,160.,170.]

def test_valuation_uses_same_capital_time_boundary():
    days,capital=inputs()
    base=dict(htsc_code=['A'],report_date=pd.to_datetime(['2025-12-31']),announce_date=pd.to_datetime(['2026-04-01']))
    income=pd.DataFrame(dict(base,revenue=[100.],net_profit_excl_min_int_inc=[20.]))
    balance=pd.DataFrame(dict(base,tot_shrhldr_eqy_excl_min_int=[50.]))
    per=pd.DataFrame(dict(base,equity_roe=[.4],net_roe=[.4]))
    actual=load('qmt公司数据获取').build_fundamental_valuation_frame(income,balance,per,capital,days)
    assert actual.total_capital.tolist()==[200.,400.,400.,400.,420.]
    assert actual.total_market_val.tolist()==[2000.,4000.,4000.,4000.,4200.]
