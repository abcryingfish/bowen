"""最小必要风控与普通调仓独立预算；所有约束按实际成本闭合。"""
import numpy as np


def minimal_risk_sales(holdings,nav,sellable,config,extra_cost=0.,policy_sales=None):
    h=np.asarray(holdings,float);allowed=np.asarray(sellable,bool)
    # 普通卖出只抵扣“普通费用造成的额外仓位上限收缩”，不能抵扣账户已经存在的超限。
    # 否则必要风险卖出消失，unresolved又禁止普通买入，轮动预算再次震荡。
    credit=np.zeros_like(h) if policy_sales is None else np.minimum(np.maximum(np.asarray(policy_sales,float),0),config.max_weight*extra_cost)
    capped=np.maximum(h-credit,0)
    friction=1-(1-config.slippage)*(1-config.commission)
    # 不能卖出的板块单独记录为被动超限；不可借此卖光其他板块。
    effective_nav=nav-extra_cost
    # 普通订单预算本身按净费用闭合总敞口；这里只补单板块的费用收缩。
    # 再为普通费用预卖总敞口会与策略买卖互相反馈，并制造不必要的风险订单。
    need_total=max(0.,(h.sum()-config.max_exposure*nav)/(1-config.max_exposure*friction))
    if need_total<1e-11*nav and np.max(capped-config.max_weight*effective_nav)<=1e-11*nav:return np.zeros_like(h)
    capacity=float(h[allowed].sum())
    def required(total):
        return float(np.maximum(capped[allowed]-config.max_weight*(effective_nav-friction*total),0).sum())
    left=min(need_total,capacity);right=capacity
    if required(left)>left+1e-10:
        for _ in range(64):
            mid=(left+right)/2
            if required(mid)>mid:left=mid
            else:right=mid
        total=right
    else:total=left
    total=min(total,config.turnover_limit*nav/(1-config.slippage),capacity)
    result=np.where(allowed,np.maximum(capped-config.max_weight*(effective_nav-friction*total),0),0)
    if result.sum()>total:
        result*=total/result.sum()
    else:
        residual=total-result.sum()
        # 单板块约束求根的舍入残差不能散布成90个假风险单，进而屏蔽正常买入。
        if residual>1e-11*nav:
            remaining=np.where(allowed,np.maximum(h-result,0),0)
            if remaining.sum()>0:result+=residual*remaining/remaining.sum()
    return np.minimum(result,h)


def _plan_orders(qty,prices,previous_close,valid,target,cash,config,extra_cost=0.,policy_sales=None,permissions=None,blocked_policy=None):
    q=np.asarray(qty,float);p=np.asarray(prices,float);prev=np.asarray(previous_close,float)
    valid=np.asarray(valid,bool);target=np.asarray(target,float)
    if any(x.shape!=q.shape for x in (p,prev,valid,target)):raise ValueError('订单输入形状不一致')
    if not all(np.isfinite(x).all() for x in (q,p,prev,target)) or (p<=0).any() or (prev<=0).any() or (q<-1e-8).any():
        raise ValueError('订单输入非法')
    if not np.isfinite(cash) or cash<-1e-6:raise ValueError('现金非法')
    if (target<0).any() or target.max()>config.max_weight+1e-8 or target.sum()>config.max_exposure+1e-8:
        raise ValueError('目标仓位超限')
    h=q*p;nav=float(cash+h.sum())
    if nav<=0:raise ValueError('账户净值非正')
    move=p/prev-1
    sellable=valid&(move>=-config.move_limit-1e-12)
    buyable=valid&(move<=config.move_limit+1e-12)
    fs=1-(1-config.slippage)*(1-config.commission)
    fb=(1+config.slippage)*(1+config.commission)-1
    risk=minimal_risk_sales(h,nav,sellable,config,extra_cost,policy_sales)
    risk_total=float(risk.sum());risk_gross=risk_total*(1-config.slippage)
    rh=h-risk;rn=nav-fs*risk_total;rc=cash+risk_total*(1-fs)
    current=rh/rn
    delta=(target-current)*rn
    threshold=np.maximum(config.deadband,config.relative_deadband*np.maximum(current,target))
    eligible=np.abs(target-current)>=threshold-1e-14
    buys=np.where(eligible&buyable&(delta>0)&(risk<=1e-10),delta,0.)
    sells=np.where(eligible&sellable&(delta<0),np.minimum(-delta,rh),0.)
    if blocked_policy is not None:
        buys[blocked_policy]=0.;sells[blocked_policy]=0.
    if permissions is not None:
        allow_buy,allow_sell,mature=permissions
        buys[~allow_buy]=0.;sells[~allow_sell]=0.
        sells[~mature]=np.minimum(sells[~mature],np.maximum(rh[~mature]-.002*rn,0))
        # 已持20个时只能在实际完全退出后另一天开仓，不预借名额。
        held=q>1e-10
        new=np.flatnonzero((buys>0)&~held)
        slots=max(0,config.max_positions-int(held.sum()))
        ranked=new[np.argsort(-buys[new],kind='stable')]
        buys[ranked[slots:]]=0.
    # 恢复风险上限尚未完成时不再开新风险，剩余换手优先给必要卖出。
    unresolved=current.sum()>config.max_exposure+1e-8 or (current>config.max_weight+1e-8).any()
    if unresolved:buys[:]=0.
    floor=min(float(current.sum()),float(target.sum()))
    ceiling=min(config.max_exposure,max(float(current.sum()),float(target.sum())))
    if permissions is not None:
        # 最小新仓按成交后NAV计；既有持仓因费用被动增重，需要极小费用缓冲。
        # 仍不突破总仓位上限，不修改已有持仓的普通步长/换手/最小成交门槛。
        new_weight=config.min_open_weight*int(np.count_nonzero((q<=1e-10)&(buys>0)))
        if new_weight:
            minimum_open_exposure=float(current.sum())*(1+fb*new_weight)+new_weight
            ceiling=min(config.max_exposure,max(ceiling,minimum_open_exposure))
    remaining=max(0.,config.turnover_limit*nav-risk_gross)
    # 每次只能缩小订单，过滤小单后重新闭合，避免遗漏卖单后超买/遗漏买单后过卖。
    for _ in range(256):
        old=np.r_[buys,sells].copy();b=float(buys.sum());s=float(sells.sum())
        max_sell=max(0.,(rh.sum()-floor*rn+b*(1+floor*fb))/(1-floor*fs))
        if s>max_sell and s>0:sells*=max_sell/s
        s=float(sells.sum())
        max_buy=max(0.,(ceiling*rn-rh.sum()+s*(1-ceiling*fs))/(1+ceiling*fb))
        max_buy=min(max_buy,max(0.,(rc+s*(1-fs))/(1+fb)))
        if buys.sum()>max_buy and buys.sum()>0:buys*=max_buy/buys.sum()
        final_nav=rn-fs*s-fb*buys.sum()
        buys=np.minimum(buys,np.maximum(config.max_weight*final_nav-rh+sells,0))
        gross=buys.sum()*(1+config.slippage)+sells.sum()*(1-config.slippage)
        if gross>remaining and gross>0:
            buys*=remaining/gross;sells*=remaining/gross
        buys[buys*(1+config.slippage)<config.deadband*nav-1e-8]=0.
        if permissions is not None:
            buys[(q<=1e-10)&(buys<config.min_open_weight*final_nav-1e-6)]=0.

        sells[sells*(1-config.slippage)<config.deadband*nav-1e-8]=0.
        if np.max(abs(np.r_[buys,sells]-old))<1e-10*nav:break
    else:raise RuntimeError('订单预算未收敛')
    # 除以价格的舍入可能比真实持仓多卖1e-18份；以BT真实份额封顶避免微小负仓。
    sizes=np.maximum((buys-sells-risk)/p,-q)
    fill=p*(1+np.sign(sizes)*config.slippage)
    final_cash=cash-float(np.dot(sizes,fill))-float(np.dot(abs(sizes),fill))*config.commission
    final_hold=(q+sizes)*p;final_nav=float(final_cash+final_hold.sum())
    gross=float(np.dot(abs(sizes),fill))
    if final_cash<-1e-5 or (q+sizes).min()<-1e-8 or gross>config.turnover_limit*nav+1e-5:
        raise RuntimeError('最终现金/份额/换手未闭合')
    if not unresolved:
        if final_hold.sum()/final_nav>ceiling+1e-8 or final_hold.sum()/final_nav<floor-1e-8:
            raise RuntimeError('订单过滤后目标总敞口越界')
    if np.any((sizes>1e-8)&(final_hold/final_nav>config.max_weight+1e-8)):
        raise RuntimeError('买入导致单板块超限')
    return sizes,dict(pretrade_nav=nav,blocked=int(((delta>0)&~buyable | (delta<0)&~sellable).sum()),
        expected_turnover=gross/nav,pretrade_exposure=float(h.sum()/nav),projected_exposure=float(final_hold.sum()/final_nav),
        risk_reference_total=risk_total,risk_reference_by_sector=risk.tolist(),
        policy_reference_by_sector=(buys-sells).tolist(),risk_unresolved=bool(unresolved),
        post_risk_exposure=float(current.sum()),execution_floor=floor,execution_ceiling=ceiling,
        minimum_order_notional=config.deadband*nav)


def plan_orders(qty,prices,previous_close,valid,target,cash,config,permissions=None):
    # 首64轮严格沿用旧收敛路径。只在失败后屏蔽门槛振荡普通单，风险卖出不被屏蔽。
    blocked=np.zeros_like(np.asarray(qty),dtype=bool)
    fs=1-(1-config.slippage)*(1-config.commission)
    fb=(1+config.slippage)*(1+config.commission)-1
    for active_round in range(len(blocked)+1):
        extra_cost=0.;policy_sales=np.zeros_like(np.asarray(qty,float));previous_policy=np.zeros_like(policy_sales)
        for iteration in range(64):
            sizes,info=_plan_orders(qty,prices,previous_close,valid,target,cash,config,extra_cost,policy_sales,permissions,blocked)
            policy=np.asarray(info['policy_reference_by_sector'])
            actual_cost=float(np.maximum(policy,0).sum()*fb+np.maximum(-policy,0).sum()*fs)
            actual_sales=np.maximum(-policy,0)
            if abs(actual_cost-extra_cost)<=1e-11*info['pretrade_nav'] and np.max(abs(actual_sales-policy_sales))<=1e-11*info['pretrade_nav']:
                h=(np.asarray(qty)+sizes)*np.asarray(prices)
                rn=info['pretrade_nav']-fs*info['risk_reference_total']-actual_cost
                unresolved=h.sum()>config.max_exposure*rn+1e-8*rn or (h>config.max_weight*rn+1e-8*rn).any()
                info.update(risk_unresolved=bool(unresolved),budget_cycle_suppressed=np.flatnonzero(blocked).tolist())
                return sizes,info
            difference=np.abs(policy-previous_policy)
            switching=(np.abs(policy)>1e-10)!=(np.abs(previous_policy)>1e-10)
            extra_cost=actual_cost;policy_sales=actual_sales;previous_policy=policy.copy()
        candidates=np.flatnonzero(switching&~blocked)
        if not len(candidates):candidates=np.flatnonzero((difference>1e-11*info['pretrade_nav'])&~blocked)
        if not len(candidates):raise RuntimeError('费用预算未收敛且无可识别的振荡普通单')
        blocked[candidates[np.argmax(difference[candidates])]]=True
    raise RuntimeError('风险卖出与普通交易费用未闭合')
