"""冻结默认配置，风险参数和成交模式显式可覆盖。"""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Config:
    execution: str = 'close'
    initial_cash: float = 10_000_000.
    commission: float = .0003
    slippage: float = .005
    max_weight: float = .10
    max_exposure: float = .95
    initial_exposure: float = .80
    initial_build_max_days: int = 10
    max_sector_step: float = .02
    max_exposure_step: float = .05
    turnover_limit: float = .20
    deadband: float = .0001  # 普通订单最小成交额/NAV，1000万元时为1000元。
    relative_deadband: float = .05  # 相对当前或目标板块仓位的5%。
    move_limit: float = .098
    drawdown_target: float = .30
    drawdown_penalty: float = .5
    turnover_penalty: float = .0005
    exposure_target: float = .80
    exposure_penalty: float = .01
    reward_scale: float = 100.

    def __post_init__(self):
        import math
        if self.execution not in ('close', 'next_open'):
            raise ValueError('execution必须为close或next_open')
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
