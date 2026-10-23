"""固定尺度与可配置输入组权重；权重不是特征重要性的保证。"""
from pathlib import Path
import json
import numpy as np

EXTRA_NAMES=['net_liquidation_return','realized_pnl_to_initial','cycle_realized_return',
    'holding_unit_return','holding_peak_unit_return','holding_drawdown',
    'distance_last_buy','distance_last_sell','days_since_buy','days_since_sell',
    'has_buy_reference','has_sell_reference','remaining_sector_capacity']
POSITION_NAMES=['weight','floating_pnl','holding_days','days_since_trade','last_delta_weight',*EXTRA_NAMES,'buy_wait_days','sell_wait_days','full_exit_wait_days','valid']
POSITION_SCALES=np.array([.10,.25,1.,.10,.02,.25,.02,.25,.50,.50,.20,.10,.10,.10,.10,1.,1.,.10,5.,5.,31.,1.])
SECTOR_WIDTH=35+len(POSITION_NAMES)
ACCOUNT_SCALES=np.array([1.,1.,1.,.20,.30,.02,.05,.10,.02,1.,.10,1.,1.,1.,1.,10.,1.,.20,1.,1.])


def normalize_positions(raw):
    if raw.shape[-1]!=len(POSITION_NAMES):raise ValueError('持仓特征顺序/宽度错误')
    result=np.clip(raw/POSITION_SCALES,-8,8)
    result[:,-1]=raw[:,-1]
    return result


def load_profile(name):
    data=json.loads(Path(__file__).with_name('input_weights.json').read_text(encoding='utf-8'))
    profile=data['profiles'][name]
    required={'market','probability','position','pnl','cost','risk','time'}
    if set(profile)!=required or any(not np.isfinite(v) or not 0<=v<=8 for v in profile.values()):
        raise ValueError('输入组权重须完整且在0到8之间')
    return profile


def weight_vectors(profile):
    sector_groups=['market']*11+['probability']*24+[
        'position','pnl','time','time','position',
        'pnl','pnl','pnl','pnl','pnl','risk','cost','cost','time','time','cost','cost','position','time','time','time',None]
    extra_groups=['market']*5+['pnl','risk','position','risk','risk','market','market','market','risk','position','risk','pnl','pnl','time','position','time','risk','risk','position','risk']
    assert len(sector_groups)==SECTOR_WIDTH
    return [1. if g is None else profile[g] for g in sector_groups],[profile[g] for g in extra_groups]
