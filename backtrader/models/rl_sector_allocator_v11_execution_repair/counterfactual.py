"""成熟窗口双BT反事实；未来数据只形成训练奖励，不进入决策状态。"""
import copy
import numpy as np
from .environment import SectorEnv


def compare_event(panel,cfg,policy,start_index,end_index,prefix,action,horizon=20,benchmark_cache=None):
    """重放相同历史账户；本次执行/跳过普通调仓，未来冻结策略且记忆分离。"""
    histories=[];reference_cache={} if benchmark_cache is None else benchmark_cache
    for skip in (False,True):
        env=SectorEnv(panel,cfg,str(panel.dates[start_index]),str(panel.dates[end_index]),record=True)
        # 两分支使用相同只读基准；仅复用基准账本，绝不共享策略账户或LSTM记忆。
        env.benchmark_cache=reference_cache
        state=None;episode_start=np.ones(1,bool)
        try:
            obs,info=env.reset(seed=0)
            for past in prefix:
                _,state=policy.predict(obs,state=state,episode_start=episode_start,deterministic=True)
                episode_start[:]=False
                obs,_,done,_,info=env.step(past)
                if done:raise ValueError('反事实前缀超过episode')
            decision_index=int(np.searchsorted(panel.dates,info['date']))
            if decision_index+horizon>end_index:raise ValueError('对照窗口尚未成熟或越过训练边界')
            initial_nav=info['nav'];initial_obs=obs.copy();before_orders=len(env.orders)
            # 两分支均消费相同决策前观测，随后hidden/cell独立演化。
            _,state=policy.predict(obs,state=state,episode_start=episode_start,deterministic=True)
            episode_start[:]=False
            if skip:
                weights=np.asarray(env.positions[-1]['weights'])
                target=np.minimum(weights,cfg.max_weight)
                if target.sum()>cfg.max_exposure:target*=cfg.max_exposure/target.sum()
                obs,_,done,_,info=env.step_target(target,phase='skip_ordinary')
            else:obs,_,done,_,info=env.step(action)
            navs=[initial_nav,info['nav']]
            traded=sum(o['value'] for o in env.orders[before_orders:])
            for _ in range(horizon-1):
                a,state=policy.predict(obs,state=state,episode_start=episode_start,deterministic=True)
                obs,_,done,_,info=env.step(a);navs.append(info['nav'])
            values=np.asarray(navs)
            histories.append(dict(initial_nav=initial_nav,final_nav=info['nav'],initial_obs=initial_obs,
                log_return=float(np.log(info['nav']/initial_nav)),
                max_drawdown=float(np.max(1-values/np.maximum.accumulate(values))),
                immediate_traded=traded,orders=len(env.orders)-before_orders,end=info['date']))
        finally:env.close()
    actual,skip=histories
    np.testing.assert_allclose(actual.pop('initial_obs'),skip.pop('initial_obs'),rtol=0,atol=0)
    assert actual['initial_nav']==skip['initial_nav'] and actual['end']==skip['end']
    value=actual['log_return']-skip['log_return']
    penalty=cfg.counterfactual_weight*max(0.,-value-cfg.counterfactual_tolerance)
    return dict(decision_date=str(panel.dates[decision_index]),maturity_date=actual['end'],horizon=horizon,
        actual=actual,skip=skip,adjustment_value=value,drawdown_improvement=skip['max_drawdown']-actual['max_drawdown'],
        unscaled_penalty=penalty,scaled_penalty=cfg.reward_scale*penalty,
        method='same prefix/account, skip ordinary once, same frozen deterministic policy; independent memory')


from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.utils import obs_as_tensor
import torch


class CounterfactualCallback(BaseCallback):
    """每rollout抽1次有成交且20日结果已成熟的事件，将惩罚归回原动作后重算GAE。"""
    def __init__(self,env,seed=11):
        super().__init__();self.source=env;self.rng=np.random.default_rng(seed);self.records=[];self.samples=[]

    def _on_rollout_start(self):self.samples=[];self.mature={}

    def _on_step(self):
        env=self.source;info=self.locals['infos'][0]
        if self.locals['dones'][0]:return True
        key=(env.start_index,env.end_index)
        self.mature[key]=int(np.searchsorted(env.panel.dates,info['date']))
        if env.config.counterfactual_weight<=0 or not env.decision_history:return True
        event=env.actions[-1]
        ordinary=[o for o in env.orders if o['decision_date']==event['date'] and abs(o['policy_size'])>1e-9]
        if ordinary:
            self.samples.append(dict(key=key,gi=int(np.searchsorted(env.panel.dates,event['date'])),
                prefix=[x.copy() for x in env.decision_history[:-1]],action=env.decision_history[-1].copy(),
                index=self.model.rollout_buffer.pos))
        return True

    def _on_rollout_end(self):
        cfg=self.source.config
        eligible=[x for x in self.samples if x['gi']+cfg.counterfactual_horizon<=self.mature.get(x['key'],-1)]
        if not eligible:return
        sample=eligible[int(self.rng.integers(len(eligible)))]
        result=compare_event(self.source.panel,cfg,self.model,*sample['key'],sample['prefix'],sample['action'],cfg.counterfactual_horizon,self.source.benchmark_cache)
        result.update(training_steps=self.num_timesteps,rollout_index=sample['index'],eligible_events=len(eligible))
        self.records.append(result)
        buffer=self.model.rollout_buffer
        buffer.rewards[sample['index'],0]-=result['scaled_penalty']
        # 重新计算末状态价值，避免RecurrentPPO callback.locals指向倒数一步的值。
        with torch.no_grad():
            obs=obs_as_tensor(self.model._last_obs,self.model.device)
            if hasattr(self.model,'_last_lstm_states'):
                starts=torch.as_tensor(self.model._last_episode_starts,dtype=torch.float32,device=self.model.device)
                last=self.model.policy.predict_values(obs,self.model._last_lstm_states.vf,starts)
            else:last=self.model.policy.predict_values(obs)
        buffer.compute_returns_and_advantage(last_values=last,dones=self.model._last_episode_starts)
        self.logger.record('counterfactual/value',result['adjustment_value'])
        self.logger.record('counterfactual/penalty',result['scaled_penalty'])
