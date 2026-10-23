"""每个episode运行一个Backtrader，通过队列与Gym逐日握手。"""
from dataclasses import replace
from pathlib import Path
import queue
import threading
import traceback
import backtrader as bt
import gymnasium as gym
import numpy as np
import pandas as pd
from gymnasium import spaces
from .config import Config
from .cost_state import CostStateBook
from .feature_config import POSITION_NAMES,normalize_positions,ACCOUNT_SCALES


class Panel:
    def __init__(self,path):
        with np.load(Path(path)/'panel.npz',allow_pickle=False) as source:
            for name in source.files:setattr(self,name,source[name])
        self.path=str(path)
        self.n=len(self.codes)


def action_weights(action,valid,config,current=None):
    a=np.asarray(action,dtype=float)
    if a.shape!=(len(valid)+1,) or not np.isfinite(a).all():raise ValueError('动作形状或数值非法')
    current=np.zeros(len(valid)) if current is None else np.asarray(current,float)
    if current.shape!=(len(valid),) or not np.isfinite(current).all() or (current<0).any():raise ValueError('当前仓位非法')
    a=np.clip(a,-1,1);valid=np.asarray(valid,bool)
    lower=np.minimum(np.maximum(current-config.max_sector_step,0),config.max_weight)*valid
    upper=np.minimum(current+config.max_sector_step,config.max_weight)*valid
    exposure=np.clip(current.sum()+a[-1]*config.max_exposure_step,0,config.max_exposure)
    # 被动超限时允许风险层突破普通调仓步长；否则同时约束每板块变化和总敞口变化。
    if lower.sum()>config.max_exposure:lower*=config.max_exposure/lower.sum()
    exposure=float(np.clip(exposure,lower.sum(),upper.sum()))
    proposal=np.clip(current+a[:-1]*config.max_sector_step,lower,upper)
    if abs(proposal.sum()-exposure)<1e-12:return proposal
    left=float(np.min(proposal-upper))-1;right=float(np.max(proposal-lower))+1
    for _ in range(42):
        midpoint=(left+right)/2
        if np.clip(proposal-midpoint,lower,upper).sum()>exposure:left=midpoint
        else:right=midpoint
    return np.clip(proposal-(left+right)/2,lower,upper)


from .execution import plan_orders
from .constraints import initial_weights,trade_permissions,constrained_weights


class InteractiveStrategy(bt.Strategy):
    params=(('bridge',None),)

    def __init__(self):
        self.env=self.p.bridge;self.pending=None;self.local_index=-1
        self.last_trade=np.full(self.env.panel.n,-1,int)
        self.entry=np.full(self.env.panel.n,-1,int)
        self.last_delta=np.zeros(self.env.panel.n)
        self.last_side=np.zeros(self.env.panel.n,int)
        self.risk_mode=False
        self.realized=0.;self.total_commission=0.;self.peak=self.env.config.initial_cash;self.maxdd=0.;self.peak_idx=0
        self.benchmark_nav=self.env.config.initial_cash
        self.benchmark_peak=self.benchmark_nav
        self.benchmark_maxdd=0.
        self.relative_peak=1.
        self.navs=[];self.returns=[];self.turnovers=[];self.step_value=0.;self.step_commission=0.;self.last_plan={}
        self.exposures=[];self.exposure_potential=self.env.config.exposure_target**2
        self.feed_index={d:i for i,d in enumerate(self.datas)}
        self.cost_book=CostStateBook(self.env.panel.n)

    def notify_order(self,order):
        if order.status in (order.Submitted,order.Accepted):return
        if order.status!=order.Completed:
            if order.status not in (order.Canceled,order.Expired):raise RuntimeError(f'订单失败: {order.getstatusname()}')
            return
        i=self.feed_index[order.data];executed=order.executed
        notional=abs(float(executed.size)*float(executed.price))
        self.step_value+=notional;self.step_commission+=float(executed.comm);self.total_commission+=float(executed.comm)
        self.realized+=float(executed.pnl)-float(executed.comm)
        gi=int(order.info['global_index']);self.last_trade[i]=gi
        self.last_side[i]=1 if order.isbuy() else -1
        self.cost_book.fill(i,float(executed.size),float(executed.price),float(executed.comm),
            float(order.info['reference_price']),gi)
        self.last_delta[i]=float(executed.size)*float(executed.price)/float(order.info['pretrade_nav'])
        if self.getposition(order.data).size<=1e-10:self.entry[i]=-1
        elif self.entry[i]<0:self.entry[i]=gi
        row=dict(date=bt.num2date(executed.dt).strftime('%Y-%m-%d'),code=order.data._name,
            side='buy' if order.isbuy() else 'sell',size=abs(float(executed.size)),price=float(executed.price),
            reference_price=float(order.info['reference_price']),value=notional,commission=float(executed.comm),
            pnl=float(executed.pnl),decision_date=order.info['decision_date'],phase=order.info['phase'],risk_size=float(order.info['risk_size']),policy_size=float(order.info['policy_size']),risk_reason=order.info['risk_reason'])
        if abs(row['price']/row['reference_price']-(1+self.env.config.slippage*(1 if order.isbuy() else -1)))>1e-10:
            raise RuntimeError('BT实际滑点与配置不符')
        if self.env.record:self.env.orders.append(row)

    def execute_target(self,target,gi,opening=False,phase='policy'):
        p=self.env.panel;cfg=self.env.config
        if phase=='initial_build':cfg=replace(cfg,deadband=0.,relative_deadband=0.)
        qty=np.array([self.getposition(d).size for d in self.datas],float)
        prices=p.open[gi] if opening else p.close[gi]
        previous=p.close[max(0,gi-1)]
        # 开盘只使用上一日有效性和本日行情存在标记，不能读取本日收盘特征。
        valid=p.valid[gi-1]&p.trade[gi] if opening else p.valid[gi]&p.trade[gi]
        di=gi-1 if opening else gi
        permissions=None
        risk_reason=''
        if phase not in ('initial_build','baseline'):
            buy,sell,mature,_=trade_permissions(gi,p.dates,self.entry,self.last_trade,self.last_side,cfg)
            # 当日开盘只读前一收盘的账户风险状态，绝不读取当日收盘。
            if self.risk_mode:
                cfg=replace(cfg,max_exposure=cfg.risk_exposure,min_exposure=0.,initial_exposure=cfg.risk_exposure,exposure_target=cfg.risk_exposure)
                target=np.minimum(target,cfg.max_weight)
                if target.sum()>cfg.max_exposure:target*=cfg.max_exposure/target.sum()
                buy[:]=False;sell[:]=False
                risk_reason='portfolio_drawdown'
            if phase=='skip_ordinary':buy[:]=False;sell[:]=False
            permissions=(buy&valid,sell&valid,mature)
        sizes,plan=plan_orders(qty,prices,previous,valid,target,float(self.broker.getcash()),cfg,permissions)
        if not risk_reason and plan['risk_reference_total']>1e-8:risk_reason='position_cap'
        if np.count_nonzero(qty+sizes>1e-10)>cfg.max_positions:raise RuntimeError('成交后持仓数量超限')
        self.last_plan=dict(**plan,phase=phase)
        for i in [*np.flatnonzero(sizes<-1e-10),*np.flatnonzero(sizes>1e-10)]:
            method=self.buy if sizes[i]>0 else self.sell
            order=method(data=self.datas[i],size=float(abs(sizes[i])))
            order.addinfo(global_index=gi,pretrade_nav=plan['pretrade_nav'],reference_price=float(prices[i]),
                decision_date=str(p.dates[gi-1 if opening else gi]),phase=phase,
                risk_size=plan['risk_reference_by_sector'][i]/prices[i],
                policy_size=plan['policy_reference_by_sector'][i]/prices[i],risk_reason=risk_reason)

    def next_open(self):
        if self.pending is not None:
            gi=self.env.start_index+self.local_index+1
            target,phase=self.pending
            self.execute_target(target,gi,opening=True,phase=phase);self.pending=None

    def nextstart_open(self):self.next_open()
    def prenext_open(self):self.next_open()

    def observation(self,gi,nav,cash,dd):
        p=self.env.panel;cfg=self.env.config
        qty=np.array([self.getposition(d).size for d in self.datas],float)
        cost=np.array([self.getposition(d).price for d in self.datas],float)
        weights=qty*p.close[gi]/nav
        floating=np.where(qty>1e-10,p.close[gi]/np.maximum(cost,1e-12)-1,0)
        holding=np.where(self.entry>=0,gi-self.entry+1,0)/252.
        since=np.where(self.last_trade>=0,gi-self.last_trade,0)/252.
        extra=self.cost_book.features(p.close[gi],nav,cfg.initial_cash,gi,cfg)
        np.testing.assert_allclose(self.cost_book.quantity,qty,atol=1e-7)
        # Remaining fee-inclusive cost and realized profit must reconcile to total account NAV.
        np.testing.assert_allclose(cfg.initial_cash+self.cost_book.realized.sum()+np.sum(qty*p.close[gi]-self.cost_book.cost),nav,atol=1e-5,rtol=1e-9)
        buy,sell,mature,full_wait=trade_permissions(gi,p.dates,self.entry,self.last_trade,self.last_side,cfg)
        elapsed=gi-self.last_trade
        buy_wait=np.where(self.last_trade<0,0,np.maximum(0,np.where(self.last_side<0,cfg.reverse_cooldown,cfg.same_direction_cooldown)-elapsed))
        sell_wait=np.where(self.last_trade<0,0,np.maximum(0,np.where(self.last_side>0,cfg.reverse_cooldown,cfg.same_direction_cooldown)-elapsed))
        dynamic_raw=np.column_stack([weights,np.clip(floating,-5,5),np.minimum(holding,10),np.minimum(since,10),self.last_delta,extra,buy_wait,sell_wait,full_wait,p.valid[gi]])
        dynamic=normalize_positions(dynamic_raw)
        ret=lambda n:nav/self.navs[-n-1]-1 if len(self.navs)>n else nav/self.navs[0]-1
        unrealized=float(np.dot(qty,p.close[gi]-cost))/cfg.initial_cash
        active_return=nav/self.benchmark_nav-1.
        active_dd=max(0.,1-(nav/self.benchmark_nav)/self.relative_peak)
        account=np.array([nav/cfg.initial_cash-1,cash/nav,weights.sum(),dd,self.maxdd,
            self.returns[-1] if self.returns else 0,ret(5),ret(20),np.std(self.returns[-20:]) if self.returns else 0,
            sum(self.turnovers[-20:]),np.dot(weights,weights),self.realized/cfg.initial_cash,unrealized,(gi-self.peak_idx)/252,
            np.mean(self.exposures),len(self.exposures)/252,active_return,active_dd,max(0,cfg.max_positions-int((qty>1e-10).sum()))/cfg.max_positions,float(self.risk_mode)],float)
        obs=np.concatenate([np.concatenate([p.features[gi],dynamic],axis=1).ravel(),p.market[gi],np.clip(account/ACCOUNT_SCALES,-8,8)]).astype('float32')
        if not np.isfinite(obs).all():raise ValueError('观测非有限')
        if self.env.record:
            self.env.positions.append(dict(date=str(p.dates[gi]),quantities=qty.tolist(),weights=weights.tolist(),cost=cost.tolist(),
                fee_inclusive_cost=self.cost_book.cost.tolist(),sector_realized_net=self.cost_book.realized.tolist(),
                position_features_raw=dynamic_raw.tolist()))
        return np.clip(obs,-100,100)

    def next(self):
        self.local_index+=1;gi=self.env.start_index+self.local_index;cfg=self.env.config
        nav=float(self.broker.getvalue());cash=float(self.broker.getcash())
        previous=self.navs[-1] if self.navs else nav
        logret=float(np.log(nav/previous))
        previous_benchmark_nav=self.benchmark_nav
        benchmark=self.env.benchmark_rows.get(str(self.env.panel.dates[gi]))
        if self.env.benchmark_enabled and benchmark is None:
            raise RuntimeError('等权BT基准缺少当前交易日，不能错位比较')
        self.benchmark_nav=float(benchmark['nav']) if benchmark is not None else nav
        self.benchmark_peak=max(self.benchmark_peak,self.benchmark_nav)
        benchmark_dd=max(0.,1-self.benchmark_nav/self.benchmark_peak)
        self.benchmark_maxdd=max(self.benchmark_maxdd,benchmark_dd)
        benchmark_logret=float(np.log(self.benchmark_nav/previous_benchmark_nav))
        excess_logret=logret-benchmark_logret
        relative_nav=nav/self.benchmark_nav
        self.relative_peak=max(self.relative_peak,relative_nav)
        active_dd=max(0.,1-relative_nav/self.relative_peak)
        self.returns.append(nav/previous-1)
        prevdd=1-previous/self.peak
        if nav>=self.peak:self.peak=nav;self.peak_idx=gi
        dd=max(0.,1-nav/self.peak);self.maxdd=max(self.maxdd,dd)
        if dd>=cfg.risk_drawdown_trigger:self.risk_mode=True
        elif dd<=cfg.risk_recovery_drawdown:self.risk_mode=False
        turnover=self.step_value/float(self.last_plan.get('pretrade_nav',previous))
        self.exposures.append(1-cash/nav)
        average_exposure=float(np.mean(self.exposures))
        # 累计不足惩罚的差分：允许低仓位日由其他高仓位日弥补，避免每日硬性80%。
        potential=len(self.exposures)*max(0,cfg.exposure_target-average_exposure)**2
        exposure_cost=cfg.exposure_penalty*(potential-self.exposure_potential)
        self.exposure_potential=potential
        dd_cost=cfg.drawdown_penalty*max(0,dd-prevdd)
        turnover_cost=cfg.turnover_penalty*turnover
        reward=cfg.reward_scale*(excess_logret-dd_cost-turnover_cost-exposure_cost)
        self.navs.append(nav);self.turnovers.append(turnover)
        if cash<-1e-5 or turnover>cfg.turnover_limit+1e-7:raise RuntimeError('现金/实际换手越界')
        obs=self.observation(gi,nav,cash,dd)
        done=gi>=self.env.end_index
        info=dict(date=str(self.env.panel.dates[gi]),nav=nav,cash=cash,exposure=1-cash/nav,drawdown=dd,max_drawdown=self.maxdd,
            turnover=turnover,commission=self.step_commission,total_commission=self.total_commission,reward=reward,
            mean_exposure=average_exposure,exposure_potential=potential,log_return=logret,
            benchmark_nav=self.benchmark_nav,benchmark_log_return=benchmark_logret,
            benchmark_drawdown=benchmark_dd,benchmark_max_drawdown=self.benchmark_maxdd,
            excess_log_return=excess_logret,active_drawdown=active_dd,risk_mode=self.risk_mode,
            exposure_penalty_cost=exposure_cost,drawdown_penalty_cost=dd_cost,
            turnover_penalty_cost=turnover_cost,**self.last_plan)
        if self.env.record:self.env.ledger.append(info.copy())
        self.step_value=0.;self.step_commission=0.
        self.env.outputs.put((obs,reward,done,info))
        if done:return
        action=self.env.inputs.get()
        if action is None:self.env.cerebro.runstop();return
        if isinstance(action,dict):
            target=action['target'];phase=action['phase'];raw=None
        else:
            current=np.array([self.getposition(d).size for d in self.datas])*self.env.panel.close[gi]/nav
            buy,sell,mature,_=trade_permissions(gi,self.env.panel.dates,self.entry,self.last_trade,self.last_side,cfg)
            target=constrained_weights(action,self.env.panel.valid[gi],cfg,current,buy,sell,mature);phase='policy';raw=np.asarray(action).tolist()
        if self.env.record:self.env.actions.append(dict(date=str(self.env.panel.dates[gi]),action=raw,
            target=None if target is None else target.tolist(),phase=phase))
        if target is None:self.last_plan={};return
        if cfg.execution=='close':self.execute_target(target,gi,phase=phase)
        else:self.pending=(target,phase)


class SectorEnv(gym.Env):
    metadata={'render_modes':[]}

    def __init__(self,panel,config=None,start='2017-01-01',end='2021-12-31',episode_days=None,record=False,benchmark_enabled=True):
        self.panel=panel if isinstance(panel,Panel) else Panel(panel);self.config=config or Config()
        dates=self.panel.dates
        eligible=np.flatnonzero((dates>=start)&(dates<=end))
        if len(eligible)<2:raise ValueError('episode至少两个交易日')
        self.first=int(eligible[0]);self.last=int(eligible[-1]);self.episode_days=episode_days;self.record=record
        self.action_space=(spaces.MultiDiscrete(np.full(self.panel.n+1,3)) if self.config.action_mode=='discrete'
            else spaces.Box(-1.,1.,shape=(self.panel.n+1,),dtype=np.float32))
        width=self.panel.n*(self.panel.features.shape[-1]+len(POSITION_NAMES))+self.panel.market.shape[-1]+20
        self.observation_space=spaces.Box(-100.,100.,shape=(width,),dtype=np.float32)
        self.thread=None;self.cerebro=None;self.terminated=True
        self.benchmark_enabled=benchmark_enabled
        self.benchmark_rows={}
        self.benchmark_cache={}

    def reset(self,seed=None,options=None):
        super().reset(seed=seed);self.close()
        self.start_index=self.first
        if self.episode_days:
            length=min(self.episode_days,self.last-self.first)
            self.start_index=int(self.np_random.integers(self.first,self.last-length+1))
            self.end_index=self.start_index+length
        else:self.end_index=self.last
        self.benchmark_rows={}
        if self.benchmark_enabled:
            key=(self.start_index,self.end_index)
            if key not in self.benchmark_cache:
                reference=SectorEnv(self.panel,self.config,str(self.panel.dates[self.start_index]),
                    str(self.panel.dates[self.end_index]),record=True,benchmark_enabled=False)
                try:
                    reference.reset(seed=0)
                    while not reference.terminated:
                        reference.step_target(None)
                    self.benchmark_cache[key]={r['date']:dict(r) for r in reference.ledger}
                finally:reference.close()
                if len(self.benchmark_cache)>8:
                    del self.benchmark_cache[next(iter(self.benchmark_cache))]
            self.benchmark_rows=self.benchmark_cache[key]
        self.inputs=queue.Queue(maxsize=1);self.outputs=queue.Queue(maxsize=1)
        self.ledger=[];self.orders=[];self.positions=[];self.actions=[];self.decision_history=[];self.terminated=False
        self.thread=threading.Thread(target=self._run,daemon=True);self.thread.start()
        obs,_,done,info=self._receive();self.terminated=done
        cfg=self.config;valid=self.panel.valid[self.start_index]
        if cfg.initial_exposure>0:
            if valid.sum()*cfg.max_weight<cfg.initial_exposure-1e-8:
                self.close();raise ValueError('有效板块数量不足以建立所需底仓')
            target=initial_weights(self.panel,self.start_index,cfg)
            for _ in range(cfg.initial_build_max_days):
                obs,_,done,_,info=self.step_target(target,phase='initial_build')
                if done:
                    self.close();raise ValueError('回测区间不足以完成建仓并进行策略操作')
                if info['exposure']>=cfg.initial_exposure-.002:break
        self.initial_info=info.copy()
        return obs,info

    def _run(self):
        try:
            cfg=self.config;p=self.panel;a=self.start_index;b=self.end_index+1
            c=bt.Cerebro(stdstats=False,cheat_on_open=cfg.execution=='next_open');self.cerebro=c
            c.broker.setcash(cfg.initial_cash);c.broker.setcommission(commission=cfg.commission)
            c.broker.set_coc(cfg.execution=='close');c.broker.set_coo(cfg.execution=='next_open')
            c.broker.set_slippage_perc(cfg.slippage,slip_open=True,slip_match=True,slip_out=True)
            dates=pd.to_datetime(p.dates[a:b])
            for j,code in enumerate(p.codes):
                frame=pd.DataFrame({'open':p.open[a:b,j],'close':p.close[a:b,j],
                    'high':np.maximum(p.open[a:b,j],p.close[a:b,j]),'low':np.minimum(p.open[a:b,j],p.close[a:b,j]),'volume':1e12},index=dates)
                c.adddata(bt.feeds.PandasData(dataname=frame),name=str(code))
            c.addstrategy(InteractiveStrategy,bridge=self)
            c.run(runonce=False,preload=True)
        except BaseException as exc:
            self.outputs.put(('error',repr(exc),traceback.format_exc()))

    def _receive(self):
        try:item=self.outputs.get(timeout=120)
        except queue.Empty:raise RuntimeError('Backtrader逐日交互超时')
        if isinstance(item[0],str):raise RuntimeError(item[1]+'\n'+item[2])
        return item

    def step(self,action):
        if self.terminated:raise RuntimeError('episode已结束，请reset')
        a=np.asarray(action,dtype=np.float32)
        if a.shape!=self.action_space.shape or not np.isfinite(a).all():raise ValueError('非法动作')
        if self.config.action_mode=='discrete':
            if not np.isin(a,[0,1,2]).all():raise ValueError('离散动作必须为0/1/2')
            self.decision_history.append(a.copy())
            return self._exchange(a-1.,remember=False)
        return self._exchange(a)

    def step_target(self,target,phase='baseline'):
        if self.terminated:raise RuntimeError('episode已结束，请reset')
        if target is not None:
            target=np.asarray(target,float)
            if target.shape!=(self.panel.n,) or not np.isfinite(target).all() or (target<0).any():raise ValueError('目标仓位非法')
            if target.sum()>self.config.max_exposure+1e-7 or target.max()>self.config.max_weight+1e-7:raise ValueError('目标超过风险上限')
        return self._exchange(dict(target=target,phase=phase))

    def _exchange(self,command,remember=True):
        if remember and not isinstance(command,dict):self.decision_history.append(np.asarray(command).copy())
        self.inputs.put(command);obs,reward,done,info=self._receive();self.terminated=done
        return obs,float(reward),done,False,info

    def close(self):
        if self.thread and self.thread.is_alive():
            try:self.inputs.put_nowait(None)
            except queue.Full:pass
            self.thread.join(timeout=10)
            if self.thread.is_alive():raise RuntimeError('BT线程没有正常退出')
        self.thread=None;self.terminated=True
