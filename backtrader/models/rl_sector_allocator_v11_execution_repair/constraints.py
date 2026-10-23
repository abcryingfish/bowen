"""仅用决策时点信息确定初始组合、名额及普通调仓上下界。"""
import numpy as np
import pandas as pd


def initial_weights(panel,gi,cfg):
    valid=np.asarray(panel.valid[gi],bool)
    # 三周期波谷看涨减波峰看跌；只决定初始候选，不使用后期收益。
    if hasattr(panel,'probabilities'):
        score=np.mean(panel.probabilities[gi,:,::2]-panel.probabilities[gi,:,1::2],axis=1)
    else:score=np.zeros(panel.n)
    candidates=np.flatnonzero(valid&np.isfinite(score))
    order=candidates[np.argsort(-score[candidates],kind='stable')][:cfg.max_positions]
    if len(order)*cfg.max_weight<cfg.initial_exposure-1e-9:raise ValueError('可选板块不足以建立初始仓位')
    w=np.zeros(panel.n)
    if len(order):w[order]=cfg.initial_exposure/len(order)
    return w


def trade_permissions(gi,dates,entry,last_trade,last_side,cfg):
    elapsed=gi-last_trade
    buy=(last_trade<0)|(elapsed>=np.where(last_side<0,cfg.reverse_cooldown,cfg.same_direction_cooldown))
    sell=(last_trade<0)|(elapsed>=np.where(last_side>0,cfg.reverse_cooldown,cfg.same_direction_cooldown))
    mature=np.ones(len(entry),bool);remaining=np.zeros(len(entry))
    for i in np.flatnonzero(entry>=0):
        until=pd.Timestamp(str(dates[entry[i]]))+pd.DateOffset(months=cfg.minimum_hold_months)
        remaining[i]=max(0,(until-pd.Timestamp(str(dates[gi]))).days)
        mature[i]=remaining[i]==0
    return buy,sell,mature,remaining


def constrained_weights(action,valid,cfg,current,buy,sell,mature):
    a=np.clip(np.asarray(action,float),-1,1);w=np.asarray(current,float);valid=np.asarray(valid,bool)
    held=w>1e-10
    if held.sum()>cfg.max_positions:raise ValueError('已有持仓数量超限')
    candidates=np.flatnonzero(~held&valid&buy&(a[:-1]>.2))
    candidates=candidates[np.argsort(-a[:-1][candidates],kind='stable')][:max(0,cfg.max_positions-int(held.sum()))]
    active=held.copy();active[candidates]=True
    lower=np.maximum(w-cfg.max_sector_step,0)
    upper=np.minimum(w+cfg.max_sector_step,cfg.max_weight)
    # 零动作不减仓；开仓2%例外于普通1个百分点调整，避免不可达开仓门槛。
    lower[held&~mature]=np.minimum(w[held&~mature],np.maximum(lower[held&~mature],.002))
    lower[~sell]=w[~sell];upper[~buy]=w[~buy]
    lower[~active]=0;upper[~active]=0
    upper[candidates]=cfg.min_open_weight
    lower[candidates]=cfg.min_open_weight
    # 风险层负责已有超限，普通目标不能放大；权限冻结保持实际仓位。
    upper=np.maximum(upper,lower)
    desired=np.clip(w+a[:-1]*cfg.max_sector_step,lower,upper)
    # 小于1个百分点且成熟的普通仓位可完整退出。
    exits=held&mature&sell&(w<=cfg.max_sector_step+1e-10)&(a[:-1]<-.5)
    desired[exits]=0;lower[exits]=0;upper[exits]=0
    exposure=np.clip(w.sum()+a[-1]*cfg.max_exposure_step,cfg.min_exposure,cfg.max_exposure)
    if lower.sum()>cfg.max_exposure+1e-8:
        # 风险减仓在执行端独立于冷却期；目标只作为方向建议。
        return np.minimum(w,cfg.max_weight)*min(1,cfg.max_exposure/max(np.minimum(w,cfg.max_weight).sum(),1e-12))
    exposure=float(np.clip(exposure,lower.sum(),upper.sum()))
    left=np.min(desired-upper)-1;right=np.max(desired-lower)+1
    for _ in range(48):
        mid=(left+right)/2
        if np.clip(desired-mid,lower,upper).sum()>exposure:left=mid
        else:right=mid
    target=np.minimum(np.clip(desired-(left+right)/2,lower,upper),cfg.max_weight)
    # 涨价可使冷却期内已有仓位被动超限；合规目标仍须限幅，执行层单独计算必要风险卖出。
    target*=min(1.,cfg.max_exposure/max(target.sum(),1e-12))
    return target
