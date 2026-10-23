"""最后阶段实际模型、注册路由、修改参数、前端数据契约与续训验收。"""
from pathlib import Path
import numpy as np
import pandas as pd
from .model import PolicyBundle,continue_training,read
from .training import ROOT
from .data import write_json
from .environment import SectorEnv
from .experiment import OUT


def run():
    from configurable_backtest import run_configured_backtest
    seed=read(ROOT/'ppo/frozen_selection.json')['next_open']['seed']
    bundle=PolicyBundle(ROOT/'ppo/next_open'/f'seed_{seed}');panel=bundle.load_panel()
    payload=dict(adopt_model='rl_sector_allocator_v5',codes=bundle.codes,start_date='2024-01-01',end_date='2025-12-31',
        run_name='881 RL v5 PPO 冻结模型接口验收',model_parameters={'write_frontend':True})
    result=run_configured_backtest(payload)
    expected=read(OUT/f'retrained_v5/next_open/ppo_seed{seed}/2024_2025/metrics.json')
    for key,value in expected.items():
        if isinstance(value,(float,int)):np.testing.assert_allclose(result['summary'][key],value,rtol=1e-9,atol=1e-9)
    positions=pd.read_parquet(result['saved_paths']['position_log']);orders=pd.read_parquet(result['saved_paths']['order_log'])
    original=pd.read_parquet(result['saved_paths']['positions'])
    assert positions.date.nunique()==len(original)
    np.testing.assert_allclose(positions.groupby('date').market_value.sum(),
        positions.groupby('date').first().eval('portfolio_value-cash_value'),rtol=1e-9,atol=1e-6)
    assert orders.status.eq('Completed').all() and orders.executed_size.ne(0).all()
    altered=run_configured_backtest({**payload,'end_date':'2024-03-31','run_name':'RL参数覆盖验收',
        'model_parameters':{'parameters':{'initial_cash':2_000_000,'slippage':.006},'write_frontend':False}})
    assert altered['config']['execution']['initial_cash']==2_000_000
    assert altered['config']['config_changes']['slippage']['inference']==.006
    fills=pd.read_parquet(altered['saved_paths']['orders'])
    np.testing.assert_allclose(fills.price/fills.reference_price,1+np.where(fills.side.eq('buy'),.006,-.006),rtol=1e-10)
    # 缺板块和请求2026须明确拒绝，不可执行子集或静默截短。
    for bad in ({**payload,'codes':bundle.codes[:-1]},{**payload,'end_date':'2026-01-01'}):
        try:run_configured_backtest(bad)
        except ValueError:pass
        else:raise AssertionError('非法请求未被拒绝')
    root=Path('D:/database/sector_rl/integration_v5');root.mkdir(parents=True,exist_ok=True)
    env=SectorEnv(panel,bundle.config,'2024-01-01','2024-03-31')
    try:
        obs,info=env.reset(seed=0)
        output=root/'inference_sample'
        if output.exists():output=root/f"inference_{result['run_tag']}"
        suggestion,_=bundle.suggest(obs,info['date'],save_to=output)
        assert len(suggestion['sectors'])==90 and suggestion['account']['target_total_exposure']<=.95+1e-9
    finally:env.close()
    continuations=[]
    for algorithm in ('ppo','lstm_ppo'):
        seed=read(ROOT/algorithm/'frozen_selection.json')['next_open']['seed']
        parent=ROOT/algorithm/'next_open'/f'seed_{seed}';destination=root/f'continue_{algorithm}'
        if not (destination/'complete.json').exists():
            done=continue_training(parent,destination,steps=512,seed=71,log_mlflow=True)
        else:done=read(destination/'complete.json')
        assert done['reload_replay_passed'] and done['selected_steps']==8704
        assert read(destination/'mlflow.json')['load_verified']
        continuations.append(str(destination))
    validation=dict(passed=True,registered_runner_replay_equal=True,parameter_overrides_verified=True,
        frontend_export_verified=True,inference_metadata_saved=True,invalid_requests_rejected=True,
        continuation_ppo_and_lstm_verified=True,continuations=continuations,frontend_run_tag=result['run_tag'],
        result=result['saved_paths'],models_unpromoted=True)
    write_json(root/'validation.json',validation);print(validation,flush=True)


if __name__=='__main__':run()
