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


def plan_orders(qty,prices,previous_close,valid,target,cash,config):
    """仅使用成交时已知价格/原目标，返回份额；正买负卖。"""
    qty=np.asarray(qty,float);prices=np.asarray(prices,float)
    nav=float(cash+np.dot(qty,prices))
    if nav<=0:raise ValueError('账户净值非正')
    target=np.minimum(np.maximum(target,0),config.max_weight)
    if target.sum()>config.max_exposure+1e-8:raise ValueError('目标仓位超限')
    current=qty*prices/nav
    delta=(target-current)*nav
    risk_reduction=(delta<0)&((current>config.max_weight+1e-10)|(current.sum()>config.max_exposure+1e-10))
    exposure_delta=float(target.sum()-current.sum())
    exposure_trade=(abs(exposure_delta)>=config.deadband)&(delta*exposure_delta>0)
    delta[(np.abs(target-current)<config.deadband)&~risk_reduction&~exposure_trade]=0
    # 预留最坏成交摩擦，避免新买入因费用缩小净值造成主动超单板块上限。
    buffer=config.turnover_limit*(config.slippage+config.commission)/(1-config.slippage)+1e-8
    delta=np.where(delta>0,np.maximum(target*nav*(1-buffer)-qty*prices,0),delta)
    delta=np.where(risk_reduction,np.minimum(delta,target*nav*(1-buffer)-qty*prices),delta)
    move=prices/previous_close-1
    blocked=(~valid)|((delta>0)&(move>config.move_limit+1e-12))|((delta<0)&(move<-config.move_limit-1e-12))
    delta[blocked]=0
    sizes=delta/prices
    sizes=np.maximum(sizes,-qty)
    fill=prices*(1+np.sign(sizes)*config.slippage)
    gross=float(np.dot(abs(sizes),fill))
    if gross>config.turnover_limit*nav:sizes*=config.turnover_limit*nav/gross
    sell=sizes<0;buy=sizes>0
    # 单板块死区可能过滤卖单但留下买单；须对最终订单再约束总敞口。
    sold_reference=float(np.sum(-sizes[sell]*prices[sell]))
    sell_proceeds=float(np.sum(-sizes[sell]*fill[sell]*(1-config.commission)))
    sell_friction=sold_reference-sell_proceeds
    buy_reference=float(np.sum(sizes[buy]*prices[buy]))
    buy_friction_rate=(1+config.slippage)*(1+config.commission)-1
    exposure_ceiling=min(config.max_exposure,max(float(current.sum()),float(target.sum())))
    max_buy_reference=max(0.,(exposure_ceiling*(nav-sell_friction)-(nav-cash-sold_reference))
        /(1+exposure_ceiling*buy_friction_rate))
    if buy_reference>max_buy_reference:sizes[buy]*=max_buy_reference/buy_reference
    available=cash+float(np.sum(-sizes[sell]*fill[sell]*(1-config.commission)))
    needed=float(np.sum(sizes[buy]*fill[buy]*(1+config.commission)))
    if needed>available:sizes[buy]*=max(0.,available-1e-8)/needed
    projected_cash=cash-float(np.dot(sizes,fill))-float(np.dot(abs(sizes),fill))*config.commission
    projected_holdings=float(np.dot(qty+sizes,prices))
    return sizes,dict(pretrade_nav=nav,blocked=int(blocked.sum()),expected_turnover=float(np.dot(abs(sizes),fill)/nav),
        pretrade_exposure=float(current.sum()),projected_exposure=projected_holdings/(projected_holdings+projected_cash))


class InteractiveStrategy(bt.Strategy):
    params=(('bridge',None),)

    def __init__(self):
        self.env=self.p.bridge;self.pending=None;self.local_index=-1
        self.last_trade=np.full(self.env.panel.n,-1,int)
        self.entry=np.full(self.env.panel.n,-1,int)
        self.last_delta=np.zeros(self.env.panel.n)
        self.realized=0.;self.total_commission=0.;self.peak=self.env.config.initial_cash;self.maxdd=0.;self.peak_idx=0
        self.navs=[];self.returns=[];self.turnovers=[];self.step_value=0.;self.step_commission=0.;self.last_plan={}
        self.exposures=[];self.exposure_potential=self.env.config.exposure_target**2
        self.feed_index={d:i for i,d in enumerate(self.datas)}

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
        self.last_delta[i]=float(executed.size)*float(executed.price)/float(order.info['pretrade_nav'])
        if self.getposition(order.data).size<=1e-10:self.entry[i]=-1
        elif self.entry[i]<0:self.entry[i]=gi
        row=dict(date=bt.num2date(executed.dt).strftime('%Y-%m-%d'),code=order.data._name,
            side='buy' if order.isbuy() else 'sell',size=abs(float(executed.size)),price=float(executed.price),
            reference_price=float(order.info['reference_price']),value=notional,commission=float(executed.comm),
            pnl=float(executed.pnl),decision_date=order.info['decision_date'],phase=order.info['phase'])
        if abs(row['price']/row['reference_price']-(1+self.env.config.slippage*(1 if order.isbuy() else -1)))>1e-10:
            raise RuntimeError('BT实际滑点与配置不符')
        if self.env.record:self.env.orders.append(row)

    def execute_target(self,target,gi,opening=False,phase='policy'):
        p=self.env.panel;cfg=self.env.config
        if phase=='initial_build':cfg=replace(cfg,deadband=0.)
        qty=np.array([self.getposition(d).size for d in self.datas],float)
        prices=p.open[gi] if opening else p.close[gi]
        previous=p.close[max(0,gi-1)]
        # 开盘只使用上一日有效性和本日行情存在标记，不能读取本日收盘特征。
        valid=p.valid[gi-1]&p.trade[gi] if opening else p.valid[gi]&p.trade[gi]
        sizes,plan=plan_orders(qty,prices,previous,valid,target,float(self.broker.getcash()),cfg)
        self.last_plan=dict(**plan,phase=phase)
        for i in [*np.flatnonzero(sizes<-1e-10),*np.flatnonzero(sizes>1e-10)]:
            method=self.buy if sizes[i]>0 else self.sell
            order=method(data=self.datas[i],size=float(abs(sizes[i])))
            order.addinfo(global_index=gi,pretrade_nav=plan['pretrade_nav'],reference_price=float(prices[i]),
                decision_date=str(p.dates[gi-1 if opening else gi]),phase=phase)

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
        dynamic=np.column_stack([weights,np.clip(floating,-5,5),np.minimum(holding,10),np.minimum(since,10),self.last_delta,p.valid[gi]])
        ret=lambda n:nav/self.navs[-n-1]-1 if len(self.navs)>n else nav/self.navs[0]-1
        unrealized=float(np.dot(qty,p.close[gi]-cost))/cfg.initial_cash
        account=np.array([nav/cfg.initial_cash-1,cash/nav,weights.sum(),dd,self.maxdd,
            self.returns[-1] if self.returns else 0,ret(5),ret(20),np.std(self.returns[-20:]) if self.returns else 0,
            sum(self.turnovers[-20:]),np.dot(weights,weights),self.realized/cfg.initial_cash,unrealized,(gi-self.peak_idx)/252,
            np.mean(self.exposures),len(self.exposures)/252],float)
        obs=np.concatenate([np.concatenate([p.features[gi],dynamic],axis=1).ravel(),p.market[gi],account]).astype('float32')
        if not np.isfinite(obs).all():raise ValueError('观测非有限')
        if self.env.record:
            self.env.positions.append(dict(date=str(p.dates[gi]),quantities=qty.tolist(),weights=weights.tolist(),cost=cost.tolist()))
        return np.clip(obs,-100,100)

    def next(self):
        self.local_index+=1;gi=self.env.start_index+self.local_index;cfg=self.env.config
        nav=float(self.broker.getvalue());cash=float(self.broker.getcash())
        previous=self.navs[-1] if self.navs else nav
        logret=float(np.log(nav/previous))
        self.returns.append(nav/previous-1)
        prevdd=1-previous/self.peak
        if nav>=self.peak:self.peak=nav;self.peak_idx=gi
        dd=max(0.,1-nav/self.peak);self.maxdd=max(self.maxdd,dd)
        turnover=self.step_value/float(self.last_plan.get('pretrade_nav',previous))
        self.exposures.append(1-cash/nav)
        average_exposure=float(np.mean(self.exposures))
        # 累计不足惩罚的差分：允许低仓位日由其他高仓位日弥补，避免每日硬性80%。
        potential=len(self.exposures)*max(0,cfg.exposure_target-average_exposure)**2
        exposure_cost=cfg.exposure_penalty*(potential-self.exposure_potential)
        self.exposure_potential=potential
        dd_cost=cfg.drawdown_penalty*max(0,dd-prevdd);turnover_cost=cfg.turnover_penalty*turnover
        reward=cfg.reward_scale*(logret-dd_cost-turnover_cost-exposure_cost)
        self.navs.append(nav);self.turnovers.append(turnover)
        if cash<-1e-5 or turnover>cfg.turnover_limit+1e-7:raise RuntimeError('现金/实际换手越界')
        obs=self.observation(gi,nav,cash,dd)
        done=gi>=self.env.end_index
        info=dict(date=str(self.env.panel.dates[gi]),nav=nav,cash=cash,exposure=1-cash/nav,drawdown=dd,max_drawdown=self.maxdd,
            turnover=turnover,commission=self.step_commission,total_commission=self.total_commission,reward=reward,
            mean_exposure=average_exposure,exposure_potential=potential,log_return=logret,
            exposure_penalty_cost=exposure_cost,drawdown_penalty_cost=dd_cost,turnover_penalty_cost=turnover_cost,**self.last_plan)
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
            target=action_weights(action,self.env.panel.valid[gi],cfg,current);phase='policy';raw=np.asarray(action).tolist()
        if self.env.record:self.env.actions.append(dict(date=str(self.env.panel.dates[gi]),action=raw,
            target=None if target is None else target.tolist(),phase=phase))
        if target is None:self.last_plan={};return
        if cfg.execution=='close':self.execute_target(target,gi,phase=phase)
        else:self.pending=(target,phase)


class SectorEnv(gym.Env):
    metadata={'render_modes':[]}

    def __init__(self,panel,config=None,start='2017-01-01',end='2021-12-31',episode_days=None,record=False):
        self.panel=panel if isinstance(panel,Panel) else Panel(panel);self.config=config or Config()
        dates=self.panel.dates
        eligible=np.flatnonzero((dates>=start)&(dates<=end))
        if len(eligible)<2:raise ValueError('episode至少两个交易日')
        self.first=int(eligible[0]);self.last=int(eligible[-1]);self.episode_days=episode_days;self.record=record
        self.action_space=spaces.Box(-1.,1.,shape=(self.panel.n+1,),dtype=np.float32)
        width=self.panel.n*(self.panel.features.shape[-1]+6)+self.panel.market.shape[-1]+16
        self.observation_space=spaces.Box(-100.,100.,shape=(width,),dtype=np.float32)
        self.thread=None;self.cerebro=None;self.terminated=True

    def reset(self,seed=None,options=None):
        super().reset(seed=seed);self.close()
        self.start_index=self.first
        if self.episode_days:
            length=min(self.episode_days,self.last-self.first)
            self.start_index=int(self.np_random.integers(self.first,self.last-length+1))
            self.end_index=self.start_index+length
        else:self.end_index=self.last
        self.inputs=queue.Queue(maxsize=1);self.outputs=queue.Queue(maxsize=1)
        self.ledger=[];self.orders=[];self.positions=[];self.actions=[];self.terminated=False
        self.thread=threading.Thread(target=self._run,daemon=True);self.thread.start()
        obs,_,done,info=self._receive();self.terminated=done
        cfg=self.config;valid=self.panel.valid[self.start_index]
        if cfg.initial_exposure>0:
            if valid.sum()*cfg.max_weight<cfg.initial_exposure-1e-8:
                self.close();raise ValueError('有效板块数量不足以建立所需底仓')
            target=valid.astype(float)*cfg.initial_exposure/valid.sum()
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
        return self._exchange(a)

    def step_target(self,target,phase='baseline'):
        if self.terminated:raise RuntimeError('episode已结束，请reset')
        if target is not None:
            target=np.asarray(target,float)
            if target.shape!=(self.panel.n,) or not np.isfinite(target).all() or (target<0).any():raise ValueError('目标仓位非法')
            if target.sum()>self.config.max_exposure+1e-7 or target.max()>self.config.max_weight+1e-7:raise ValueError('目标超过风险上限')
        return self._exchange(dict(target=target,phase=phase))

    def _exchange(self,command):
        self.inputs.put(command);obs,reward,done,info=self._receive();self.terminated=done
        return obs,float(reward),done,False,info

    def close(self):
        if self.thread and self.thread.is_alive():
            try:self.inputs.put_nowait(None)
            except queue.Full:pass
            self.thread.join(timeout=10)
            if self.thread.is_alive():raise RuntimeError('BT线程没有正常退出')
        self.thread=None;self.terminated=True
