"""真实90板块逐日压力核验；仅训练段，不查看验证年策略效果。"""
from pathlib import Path
import time
import numpy as np
from .config import Config
from .data import DEST,write_json
from .environment import Panel,SectorEnv


def validate():
    panel=Panel(DEST);results=[]
    for mode in ('close','next_open'):
        env=SectorEnv(panel,Config(execution=mode),episode_days=252,record=True)
        rng=np.random.default_rng(71);started=time.perf_counter()
        try:
            obs,first=env.reset(seed=71);done=False;steps=0
            while not done:
                obs,_,done,_,info=env.step(rng.uniform(-1,1,panel.n+1));steps+=1
                assert info['cash']>=-1e-6 and info['turnover']<=.2+1e-7
                assert np.isfinite(obs).all()
                assert min(env.positions[-1]['quantities'])>=-1e-7
                if info.get('pretrade_exposure',0)<=env.config.max_exposure+1e-10:
                    assert info.get('projected_exposure',0)<=env.config.max_exposure+1e-9
            seconds=time.perf_counter()-started
            result=dict(execution=mode,steps=steps,orders=len(env.orders),start=first['date'],end=info['date'],
                seconds=seconds,steps_per_second=steps/seconds,min_cash=min(x['cash'] for x in env.ledger),
                max_turnover=max(x['turnover'] for x in env.ledger))
            for row,pos in zip(env.ledger,env.positions):
                i=np.searchsorted(panel.dates,row['date'])
                np.testing.assert_allclose(row['nav'],row['cash']+np.dot(pos['quantities'],panel.close[i]),rtol=1e-10)
            results.append(result);print(result,flush=True)
        finally:env.close()
    out=Path('D:/database/sector_rl/checks');out.mkdir(exist_ok=True)
    write_json(out/'environment_validation_v4.json',dict(passed=True,modes=results))


if __name__=='__main__':validate()
