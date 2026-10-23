"""冻结默认配置，风险参数和成交模式显式可覆盖。"""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Config:
    action_mode: str = 'continuous'
    execution: str = 'close'
    initial_cash: float = 10_000_000.
    commission: float = .0003
    slippage: float = .005
    max_weight: float = .08
    max_exposure: float = .90
    min_exposure: float = .70
    max_positions: int = 20
    min_open_weight: float = .02
    reverse_cooldown: int = 5
    same_direction_cooldown: int = 3
    minimum_hold_months: int = 1
    risk_drawdown_trigger: float = .25
    risk_exposure: float = .50
    risk_recovery_drawdown: float = .15
    initial_exposure: float = .80
    initial_build_max_days: int = 10
    max_sector_step: float = .01
    max_exposure_step: float = .05
    turnover_limit: float = .10
    deadband: float = .002
    relative_deadband: float = .10
    move_limit: float = .098
    drawdown_target: float = .30
    drawdown_penalty: float = .5
    turnover_penalty: float = .0005
    exposure_target: float = .80
    exposure_penalty: float = .01
    reward_scale: float = 100.
    counterfactual_weight: float = 0.
    counterfactual_tolerance: float = .0005
    counterfactual_horizon: int = 20

    def __post_init__(self):
        import math
        if self.action_mode not in ('continuous','discrete'):raise ValueError('动作模式非法')
        if self.execution not in ('close', 'next_open'):
            raise ValueError('execution必须为close或next_open')
        if not 0<=self.min_exposure<=self.max_exposure:raise ValueError('仓位范围非法')
        if self.max_positions<1 or self.max_positions*self.max_weight<self.initial_exposure:raise ValueError('名额容量不足')
        if not 0<self.min_open_weight<=self.max_weight:raise ValueError('新仓下限非法')
        if min(self.reverse_cooldown,self.same_direction_cooldown,self.minimum_hold_months)<0:raise ValueError('周期非法')
        if not 0<=self.risk_recovery_drawdown<self.risk_drawdown_trigger<self.drawdown_target:raise ValueError('风险阈值非法')
        if not 0<=self.risk_exposure<=self.max_exposure:raise ValueError('风险仓位非法')
        if self.counterfactual_weight<0 or self.counterfactual_tolerance<0 or self.counterfactual_horizon<1:raise ValueError('对照奖励非法')
        if any(not math.isfinite(v) for v in asdict(self).values() if isinstance(v, (int, float))):
            raise ValueError('参数必须为有限数')
        if self.initial_cash <= 0 or not 0 < self.max_weight <= self.max_exposure <= 1:
            raise ValueError('资金或仓位上限非法')
        if not 0 < self.turnover_limit <= 2 or not 0 <= self.deadband < self.max_weight:
            raise ValueError('换手/死区非法')
        if not 0<=self.relative_deadband<1:raise ValueError('相对调仓门槛非法')
        if not 0 <= self.commission < .1 or not 0 <= self.slippage < .1 or not 0 < self.move_limit < 1:
            raise ValueError('成本/涨跌幅参数非法')
        if min(self.drawdown_penalty, self.turnover_penalty,self.exposure_penalty) < 0 or self.reward_scale <= 0 or not 0 < self.drawdown_target < 1:
            raise ValueError('奖励/回撤参数非法')
        if not 0<=self.exposure_target<=self.max_exposure:raise ValueError('平均仓位目标不能超过总仓位上限')
        if not 0<=self.initial_exposure<=self.max_exposure:raise ValueError('初始仓位超过上限')
        if not isinstance(self.initial_build_max_days,int) or self.initial_build_max_days<1:raise ValueError('建仓天数非法')
        if not 0<self.max_sector_step<=1 or not 0<self.max_exposure_step<=1:raise ValueError('仓位调整步长非法')

    def to_dict(self):
        return asdict(self)
