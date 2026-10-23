import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
import numpy as np
from models.rl_sector_allocator_v7_repeat_learning.cost_state import CostStateBook
from models.rl_sector_allocator_v7_repeat_learning.config import Config
from models.rl_sector_allocator_v7_repeat_learning.feature_config import POSITION_NAMES,normalize_positions,weight_vectors,load_profile,SECTOR_WIDTH


def test_partial_sale_allocates_buy_fee_once_and_reconciles():
    b=CostStateBook(1);cash=10000.
    b.fill(0,10,100.5,.3015,100,0);cash-=1005.3015
    b.fill(0,-4,109.45,.13134,110,1);cash+=437.8-.13134
    assert np.isclose(b.cost[0],603.1809)
    assert np.isclose(b.realized[0],437.8-.13134-402.1206)
    assert np.isclose(10000+b.realized.sum()+(b.quantity*110-b.cost).sum(),cash+660)
    features=b.features(np.array([110.]),cash+660,10000,1,Config())
    expected=(660*.995*.9997-603.1809)/603.1809
    assert np.isclose(features[0,0],expected)


def test_averaging_down_does_not_create_profit_in_unitized_path():
    b=CostStateBook(1)
    b.fill(0,10,100.,0.,100.,0)
    b.mark(0,80.)
    assert np.isclose(b.unit[0],.8)
    b.fill(0,10,80.,0.,80.,1)
    assert np.isclose(b.unit[0],.8)
    assert np.isclose(b.cost[0]/b.quantity[0],90.)
    assert np.isclose(1-b.unit[0]/b.peak[0],.2)


def test_close_reentry_resets_episode_but_keeps_realized():
    b=CostStateBook(1)
    b.fill(0,2,10.,0.,10.,0);b.fill(0,-2,12.,0.,12.,1)
    assert b.cost[0]==0 and b.realized[0]==4
    b.fill(0,1,8.,0.,8.,4)
    assert b.realized[0]==4 and b.cycle_realized[0]==0
    assert b.unit[0]==1 and b.peak[0]==1 and b.last_sell_price[0]==0


def test_scales_and_weight_groups_keep_valid_mask_unscaled():
    raw=np.zeros((2,len(POSITION_NAMES)));raw[:,-1]=[0,1]
    assert np.array_equal(normalize_positions(raw)[:,-1],[0,1])
    sector,extra=weight_vectors(load_profile('pnl_cost_4x'))
    assert len(sector)==SECTOR_WIDTH and len(extra)==21
    assert sector[35+POSITION_NAMES.index('net_liquidation_return')]==4
    assert sector[35+POSITION_NAMES.index('distance_last_buy')]==3
    assert sector[-1]==1
