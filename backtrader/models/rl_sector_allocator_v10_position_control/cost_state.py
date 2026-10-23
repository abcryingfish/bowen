"""真实成交驱动的逐板块成本、净损益和消除申赎影响的持仓净值。"""
import numpy as np


class CostStateBook:
    def __init__(self,n):
        self.quantity=np.zeros(n);self.cost=np.zeros(n);self.realized=np.zeros(n)
        self.cycle_realized=np.zeros(n);self.cycle_paid=np.zeros(n)
        self.unit=np.ones(n);self.peak=np.ones(n);self.mark_price=np.zeros(n)
        self.last_buy_price=np.zeros(n);self.last_sell_price=np.zeros(n)
        self.last_buy_day=np.full(n,-1);self.last_sell_day=np.full(n,-1)

    def mark(self,i,reference):
        if self.quantity[i]>1e-10 and self.mark_price[i]>0:
            self.unit[i]*=reference/self.mark_price[i]
            self.peak[i]=max(self.peak[i],self.unit[i])
        self.mark_price[i]=reference

    def fill(self,i,signed,fill_price,commission,reference,day):
        if not all(np.isfinite(x) for x in (signed,fill_price,commission,reference)) or min(fill_price,reference)<=0 or commission<0:
            raise ValueError('成本账本成交非法')
        before=self.quantity[i]
        if signed<0 and -signed>before+1e-7:raise ValueError('成本账本超卖')
        opening=signed>0 and before<=1e-10
        if opening:
            self.cycle_realized[i]=0.;self.cycle_paid[i]=0.;self.unit[i]=1.;self.peak[i]=1.
            self.last_buy_price[i]=self.last_sell_price[i]=0.
            self.last_buy_day[i]=self.last_sell_day[i]=-1
        self.mark(i,reference)
        if signed>0:
            paid=signed*fill_price+commission
            # Deposit at prevailing market value, then debit actual trading friction.
            self.unit[i]*=(before+signed)*reference/(before*reference+paid)
            self.cost[i]+=paid;self.cycle_paid[i]+=paid
            self.last_buy_price[i]=fill_price;self.last_buy_day[i]=day
        elif signed<0:
            sold=min(-signed,before);proceeds=sold*fill_price-commission
            allocated=self.cost[i]*sold/before
            self.cost[i]-=allocated
            profit=proceeds-allocated
            self.realized[i]+=profit;self.cycle_realized[i]+=profit
            friction=sold*reference-proceeds
            self.unit[i]*=(before*reference-friction)/(before*reference)
            self.last_sell_price[i]=fill_price;self.last_sell_day[i]=day
        self.quantity[i]=max(0.,before+signed)
        if self.quantity[i]<=1e-10:
            if self.cost[i]>1e-4:raise ValueError('清仓残余成本过大')
            self.cost[i]=0.
        self.peak[i]=max(self.peak[i],self.unit[i])

    def features(self,prices,nav,initial_cash,day,config):
        for i,price in enumerate(prices):self.mark(i,float(price))
        held=self.quantity>1e-10
        value=self.quantity*prices
        net_exit=value*(1-config.slippage)*(1-config.commission)
        net_pnl=np.divide(net_exit-self.cost,self.cost,out=np.zeros_like(value),where=held&(self.cost>0))
        bought=self.last_buy_price>0;sold=self.last_sell_price>0
        distance_buy=np.divide(prices,self.last_buy_price,out=np.ones_like(value),where=bought)-1
        distance_sell=np.divide(prices,self.last_sell_price,out=np.ones_like(value),where=sold)-1
        features=np.column_stack([
            net_pnl,self.realized/initial_cash,
            np.divide(self.cycle_realized,self.cycle_paid,out=np.zeros_like(value),where=self.cycle_paid>0),
            np.where(held,self.unit-1,0),np.where(held,self.peak-1,0),
            np.where(held,1-self.unit/self.peak,0),
            distance_buy,distance_sell,
            np.where(bought,day-self.last_buy_day,0)/252.,np.where(sold,day-self.last_sell_day,0)/252.,
            bought.astype(float),sold.astype(float),
            np.maximum(config.max_weight-value/nav,0),
        ])
        if not np.isfinite(features).all():raise ValueError('成本状态非有限')
        return features
