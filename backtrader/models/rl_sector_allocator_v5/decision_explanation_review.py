"""解释冻结策略动作：先复现原推理，再统计成交条件和局部输入敏感性。"""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from .adjustment_effect_review import ROOT, DATA, MODELS, read, write
from .environment import Panel, action_weights
from .model import PolicyBundle

OUT=ROOT/'holding_review'/'decision_explanation'


def observations(model,panel):
    folder=ROOT/'runs'/model
    ledger=pd.read_parquet(folder/'ledger.parquet')
    positions=pd.read_parquet(folder/'positions.parquet').set_index('date')
    trades=pd.read_csv(ROOT/'holding_review'/model/'trade_audit.csv').to_dict('records')
    actions=pd.read_parquet(folder/'actions.parquet').query("phase=='policy'").set_index('date')
    dates=pd.Index(panel.dates);codes=pd.Index(panel.codes)
    last=np.full(panel.n,-1);entry=np.full(panel.n,-1);last_delta=np.zeros(panel.n)
    cumulative_qty=np.zeros(panel.n);realized=0.;oi=0;peak=1e7;peak_idx=0
    navs=[];turnovers=[];returns=[];result=[]
    for account in ledger.itertuples():
        gi=int(dates.get_loc(account.date))
        while oi<len(trades) and (trades[oi]['date']<=account.date if 'next_open' in model else trades[oi]['date']<account.date):
            o=trades[oi];oi+=1;j=int(codes.get_loc(o['code']));fill_i=int(dates.get_loc(o['date']))
            signed=o['size']*(1 if o['side']=='buy' else -1)
            cumulative_qty[j]+=signed
            last[j]=fill_i;last_delta[j]=signed*o['price']/o['pretrade_nav']
            if cumulative_qty[j]<=1e-10:entry[j]=-1
            elif entry[j]<0:entry[j]=fill_i
            realized+=o['pnl']-o['commission']
        position=positions.loc[account.date]
        np.testing.assert_allclose(cumulative_qty,position.quantities,atol=1e-7)
        qty,cost=np.array(position.quantities),np.array(position.cost)
        nav=account.nav
        returns.append(nav/navs[-1]-1 if navs else 0.)
        navs.append(nav);turnovers.append(account.turnover)
        if nav>=peak:peak=nav;peak_idx=gi
        weights=qty*panel.close[gi]/nav
        floating=np.where(qty>1e-10,panel.close[gi]/np.maximum(cost,1e-12)-1,0)
        holding=np.where(entry>=0,gi-entry+1,0)/252.
        since=np.where(last>=0,gi-last,0)/252.
        dynamic=np.column_stack([weights,np.clip(floating,-5,5),np.minimum(holding,10),np.minimum(since,10),last_delta,panel.valid[gi]])
        ret=lambda n:nav/navs[-n-1]-1 if len(navs)>n else nav/navs[0]-1
        account_features=np.array([nav/1e7-1,account.cash/nav,weights.sum(),account.drawdown,account.max_drawdown,
            returns[-1],ret(5),ret(20),np.std(returns[-20:]),sum(turnovers[-20:]),np.dot(weights,weights),
            realized/1e7,np.dot(qty,panel.close[gi]-cost)/1e7,(gi-peak_idx)/252,account.mean_exposure,len(navs)/252])
        obs=np.clip(np.concatenate([np.column_stack([panel.features[gi],dynamic]).ravel(),panel.market[gi],account_features]),-100,100).astype('float32')
        if account.date in actions.index:
            result.append((account.date,gi,obs,actions.loc[account.date]))
    return result,ledger


def condition_tables(model,panel,ledger):
    source=ROOT/'holding_review'/'position_control_comparison'/f'{model}_decision_sector.parquet'
    base=pd.read_parquet(source)
    schema=read(DATA/'feature_schema.json')
    columns=schema['probability_columns']+['return_1','return_5','return_20','vol_20','relative_20',
        '20d_波谷看涨_change_5','20d_波峰看跌_change_5']
    features=pd.read_parquet(DATA/'feature_panel.parquet',columns=['htsc_code','time']+columns)
    features['decision_date']=features.time.dt.strftime('%Y-%m-%d')
    features=features.rename(columns={'htsc_code':'code'})
    base=base.merge(features.drop(columns='time'),on=['decision_date','code'],validate='one_to_one')
    base=base.merge(ledger[['date','exposure','drawdown']].rename(columns={'date':'decision_date'}),on='decision_date',validate='many_to_one')
    base['bull_edge_20']=base['20d_波谷看涨']-base['20d_波峰看跌']
    conditions={
        '20日跌至少5%':base.return20.le(-.05), '20日涨至少5%':base.return20.ge(.05),
        '持仓浮亏至少10%':base.floating_pnl.le(-.10), '持仓浮盈至少20%':base.floating_pnl.ge(.20),
        '20日看涨比看跌高至少5个百分点':base.bull_edge_20.ge(.05),
        '20日看跌比看涨高至少5个百分点':base.bull_edge_20.le(-.05),
        '20日看涨概率近5日上升至少5个百分点':base['20d_波谷看涨_change_5'].ge(.05),
        '20日看跌概率近5日上升至少5个百分点':base['20d_波峰看跌_change_5'].ge(.05),
        '当前仓位低于1%':base.weight.lt(.01), '当前仓位1%-3%':base.weight.ge(.01)&base.weight.lt(.03),
        '当前仓位至少3%':base.weight.ge(.03),
        '账户回撤至少20%':base.drawdown.ge(.20), '账户回撤低于5%':base.drawdown.lt(.05),
        '账户总仓位至少94%':base.exposure.ge(.94), '账户总仓位低于90%':base.exposure.lt(.90),
    }
    result=[]
    for period,start in [('all','2019-01-01'),('recent','2024-01-01')]:
        eligible=base.eligible & base.decision_date.ge(start)
        for name,mask in {'全部有效持仓':pd.Series(True,index=base.index),**conditions}.items():
            part=base[eligible&mask]
            if not len(part):continue
            result.append(dict(model=model,period=period,condition=name,opportunities=len(part),
                buy_count=int(part.buy_nav.gt(1e-10).sum()),sell_count=int(part.sell_nav.gt(1e-10).sum()),
                buy_rate=float(part.buy_nav.gt(1e-10).mean()),sell_rate=float(part.sell_nav.gt(1e-10).mean()),
                buy_nav=part.buy_nav.sum(),sell_nav=part.sell_nav.sum(),
                mean_target_delta_bp=1e4*part.target_delta.mean()))
    return pd.DataFrame(result),base


def run_model(model):
    dest=OUT/model;dest.mkdir(parents=True,exist_ok=True)
    manifest=read(ROOT/'run_manifest.json');item=next(x for x in manifest['models'] if x['model']==model)
    frozen=read(ROOT.parent/'evaluation_v5/frozen_selection.json')
    chosen=next(x for x in frozen if x['algorithm']==item['algorithm'] and x['execution']==item['execution'] and x['seed']==item['seed'])
    bundle=PolicyBundle(chosen['folder']);panel=Panel(DATA)
    records,ledger=observations(model,panel)
    state=None;errors=[];probes=[];recent_number=0
    rng=np.random.default_rng(20260921)
    raw_features=pd.read_parquet(DATA/'feature_panel.parquet')
    raw_features['date']=raw_features.time.dt.strftime('%Y-%m-%d')
    raw_features=raw_features.set_index(['date','htsc_code'])
    std=np.array(bundle.normalization['sector_std']);mean=np.array(bundle.normalization['sector_mean'])
    schema=bundle.schema['sector_features']
    for k,(date,gi,obs,saved) in enumerate(records):
        episode=np.array([k==0])
        before_state=None if state is None else tuple(s.copy() for s in state)
        predicted,new_state=bundle.predict(obs,state=before_state,episode_start=episode)
        error=float(np.max(abs(np.array(saved.action)-predicted)))
        errors.append(error)
        if error>2e-5:
            raise AssertionError(f'{model} {date}: restored inference mismatch {error}')
        if date>='2024-01-01':
            # Deterministic sparse dates; inspect 3 sizable holdings each, preserving actual LSTM past state.
            if recent_number%10==0:
                sectors=obs[:90*41].reshape(90,41)
                held=np.flatnonzero((sectors[:,35]>=.005)&(sectors[:,-1]>.5))
                if len(held):
                    js=np.sort(rng.choice(held,size=min(3,len(held)),replace=False))
                    variations=[];descriptions=[]
                    for j in js:
                        for kind,sign in [('bull_current',1),('bull_current',-1),('bear_current',1),('bear_current',-1),('floating_pnl',1),('floating_pnl',-1)]:
                            variant=obs.copy();v=variant[:90*41].reshape(90,41)
                            if kind=='floating_pnl':
                                v[j,36]=np.clip(v[j,36]+sign*.10,-.99,5)
                                # Account unrealized PnL is adjusted consistently with per-sector implied cost change.
                                weight=float(sectors[j,35]);nav_ratio=float(obs[-16]+1)
                                old=float(sectors[j,36]);new=float(v[j,36])
                                change=weight*nav_ratio*(1/(1+old)-1/(1+new))
                                variant[-4]+=change
                                variant[-5]-=change
                            else:
                                suffix='波谷看涨' if kind=='bull_current' else '波峰看跌'
                                for horizon in ('ultra_short','5d','20d'):
                                    name=f'{horizon}_{suffix}';idx=schema.index(name)
                                    actual=panel.probabilities[gi,j,bundle.schema['probability_columns'].index(name)]
                                    delta=np.clip(actual+sign*.05,0,1)-actual
                                    v[j,idx]=np.clip((actual+delta-mean[idx])/std[idx],-8,8)
                                    for days in (1,5,20):
                                        ix=schema.index(f'{name}_change_{days}')
                                        raw=raw_features.loc[(date,str(panel.codes[j])),f'{name}_change_{days}']
                                        v[j,ix]=np.clip((raw+delta-mean[ix])/std[ix],-8,8)
                            variations.append(np.clip(variant,-100,100));descriptions.append((j,kind,sign))
                    batch=np.array(variations,dtype=np.float32)
                    recurrent=None if before_state is None else tuple(np.repeat(s,len(batch),axis=1) for s in before_state)
                    changed,_=bundle.policy.predict(batch,state=recurrent,episode_start=np.repeat(episode,len(batch)),deterministic=True)
                    current=sectors[:,35].astype(float);valid=sectors[:,-1]>.5
                    baseline=action_weights(predicted,valid,bundle.config,current)
                    for a,(j,kind,sign) in zip(changed,descriptions):
                        target=action_weights(a,valid,bundle.config,current)
                        probes.append(dict(model=model,date=date,code=str(panel.codes[j]),feature=kind,direction=sign,
                            raw_action_change=float(a[j]-predicted[j]),total_action_change=float(a[-1]-predicted[-1]),
                            own_target_change_bp=float(1e4*(target[j]-baseline[j])),
                            baseline_target_weight=float(baseline[j]),changed_target_weight=float(target[j])))
            recent_number+=1
        state=new_state
    pd.DataFrame(probes).to_csv(dest/'local_sensitivity.csv',index=False,encoding='utf-8-sig')
    table,joined=condition_tables(model,panel,ledger)
    table.to_csv(dest/'condition_rates.csv',index=False,encoding='utf-8-sig')
    joined.to_parquet(dest/'decision_sector_evidence.parquet',index=False)
    # Exact real examples, ordered by ordinary notional/NAV; include forced component explicitly.
    trades=pd.read_csv(ROOT/'holding_review'/model/'trade_audit.csv')
    actual=trades[trades.phase.eq('policy')&trades.policy_size.abs().gt(1e-8)&trades.decision_date.ge('2024-01-01')].copy()
    extra=['decision_date','code','20d_波谷看涨','20d_波峰看跌','20d_波谷看涨_change_5','20d_波峰看跌_change_5','return20','drawdown']
    actual=actual.merge(joined[extra],on=['decision_date','code'],validate='one_to_one')
    actual['ordinary_nav']=abs(actual.policy_size)*actual.price/actual.pretrade_nav
    examples=pd.concat([actual[actual.policy_size.gt(0)].nlargest(4,'ordinary_nav'),actual[actual.policy_size.lt(0)].nlargest(4,'ordinary_nav')])
    examples.to_csv(dest/'actual_examples.csv',index=False,encoding='utf-8-sig')
    check=dict(model=model,predictions_verified=len(errors),maximum_action_error=max(errors),
        sensitivity_probes=len(probes),probe_dates=len({p['date'] for p in probes}),probe_sectors=len({p['code'] for p in probes}),
        source_model_sha256=bundle.complete['selected_sha256'],
        note='Actual predictions restored before sensitivity. Perturb one sector current probabilities by +/-5pp (and changes consistently) or floating PnL +/-10pp; hold actual prior recurrent state fixed. Sensitivity is local, not a trading rule or causal attribution.')
    write(dest/'verification.json',check)
    print(check,flush=True)
    print(table[table.period.eq('recent')][['condition','opportunities','buy_rate','sell_rate']].round(4).to_string(index=False),flush=True)
    probe=pd.DataFrame(probes);up=probe[probe.direction.eq(1)]
    print(up.groupby('feature').own_target_change_bp.agg(['count','mean','median',lambda x:(x>0).mean()]).to_string(),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--model',choices=MODELS,required=True)
    run_model(parser.parse_args().model)
