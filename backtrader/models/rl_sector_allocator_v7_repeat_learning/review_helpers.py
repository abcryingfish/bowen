import numpy as np
import pandas as pd
from .environment import action_weights
from .feature_config import SECTOR_WIDTH,POSITION_NAMES,POSITION_SCALES

def behavior(folder,panel):
    orders=pd.read_parquet(folder/'orders.parquet');pos=pd.read_parquet(folder/'positions.parquet').set_index('date')
    ordinary=orders[orders.phase.eq('policy')&orders.policy_size.abs().gt(1e-8)]
    rows=[];ci=pd.Index(panel.codes)
    for o in ordinary.itertuples():
        j=int(ci.get_loc(o.code));p=pos.loc[o.decision_date]
        x=np.array(p.position_features_raw)[j]
        rows.append(dict(decision_date=o.decision_date,date=o.date,code=o.code,side=o.side,
            policy_size=o.policy_size,risk_size=o.risk_size,value=abs(o.policy_size)*o.price,
            net_liquidation_return=x[POSITION_NAMES.index('net_liquidation_return')],
            floating_pnl=x[POSITION_NAMES.index('floating_pnl')],weight=x[0],
            cost_distance=x[POSITION_NAMES.index('distance_last_buy')],
            holding_drawdown=x[POSITION_NAMES.index('holding_drawdown')]))
    frame=pd.DataFrame(rows)
    frame.to_csv(folder/'cost_state_at_trade.csv',index=False,encoding='utf-8-sig')
    if frame.empty:return dict(ordinary_orders=0)
    buy=frame.policy_size.gt(0);sell=frame.policy_size.lt(0)
    return dict(ordinary_orders=len(frame),buy_orders=int(buy.sum()),sell_orders=int(sell.sum()),
        buy_net_loss_value_share=float(frame.loc[buy&frame.net_liquidation_return.lt(0),'value'].sum()/max(frame.loc[buy,'value'].sum(),1e-12)),
        sell_net_profit_value_share=float(frame.loc[sell&frame.net_liquidation_return.gt(0),'value'].sum()/max(frame.loc[sell,'value'].sum(),1e-12)))

class SensitivityPolicy:
    def __init__(self,bundle):self.bundle=bundle;self.count=0;self.rows=[]
    def predict(self,obs,state=None,episode_start=None,deterministic=True):
        action,new_state=self.bundle.predict(obs,state,episode_start,deterministic)
        if self.count%20==0:
            sectors=obs[:90*SECTOR_WIDTH].reshape(90,SECTOR_WIDTH)
            held=np.flatnonzero(sectors[:,35]*.10>=.005)
            if len(held):
                j=int(held[(self.count//20)%len(held)])
                current=sectors[:,35].astype(float)*.10;valid=sectors[:,-1]>.5
                base_target=action_weights(action,valid,self.bundle.config,current)
                for feature,magnitude in [('floating_pnl',.10),('net_liquidation_return',.10),('distance_last_buy',.05),('holding_drawdown',.05)]:
                    idx=POSITION_NAMES.index(feature)
                    for sign in (-1,1):
                        delta=sign*magnitude;offset=j*SECTOR_WIDTH+35+idx
                        other=obs.copy();other[offset]=np.clip(other[offset]+delta/POSITION_SCALES[idx],-8,8)
                        if feature=='holding_drawdown':other[offset]=max(0.,other[offset])
                        changed,_=self.bundle.predict(other,state,episode_start,True)
                        target=action_weights(changed,valid,self.bundle.config,current)
                        self.rows.append(dict(step=self.count,code=self.bundle.codes[j],feature=feature,raw_delta=delta,
                            actual_delta=float((other[offset]-obs[offset])*POSITION_SCALES[idx]),
                            action_change=float(changed[j]-action[j]),exposure_action_change=float(changed[-1]-action[-1]),
                            target_weight_change_bp=float((target[j]-base_target[j])*10000),
                            total_target_change_bp=float((target.sum()-base_target.sum())*10000)))
        self.count+=1
        return action,new_state
