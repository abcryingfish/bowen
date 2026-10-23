"""完整2024–2026.08同口径等权对照；只评估既有v7，不冒充v8训练结果。"""
from pathlib import Path
import json
import pandas as pd
from .data import EVAL_DEST,sha,write_json
from .environment import Panel
from .config import Config
from .evaluation import evaluate,metrics
from .checks import validate_replay

OUT=Path('D:/database/sector_rl/evaluation_v8_excess_2019_2022/baseline_review')
OLD=Path('D:/database/sector_rl/evaluation_v7_repeat_2019_2022')

def run():
    panel=Panel(EVAL_DEST);OUT.mkdir(parents=True,exist_ok=True);rows=[]
    previous=pd.read_csv(OLD/'summary.csv')
    for mode in ('next_open','close'):
        for name in ('hold_initial','equal_weight','fixed_85'):
            path=OUT/mode/name
            result=evaluate(panel,Config(execution=mode),'2024-01-01','2026-08-31',name,path)
            audit=validate_replay(path,panel,Config(execution=mode));write_json(path/'audit.json',audit)
            rows.append(dict(mode=mode,model=name,**result))
            print(mode,name,{k:result[k] for k in ('total_return','max_drawdown','mean_exposure','actual_end')},flush=True)
        base=pd.read_parquet(OUT/mode/'hold_initial/ledger.parquet')
        group=previous[(previous['mode']==mode)&(previous.period=='2024_2026_continuous')]
        for r in group.to_dict('records'):
            folder=Path(r['folder']);ledger=pd.read_parquet(folder/'ledger.parquet')
            if ledger.date.tolist()!=base.date.tolist():raise ValueError('RL与基准交易日不一致')
            ledger['benchmark_nav']=base.nav.to_numpy()
            result=metrics(ledger.to_dict('records'),pd.read_parquet(folder/'positions.parquet').to_dict('records'),
                pd.read_parquet(folder/'orders.parquet').to_dict('records'),10_000_000,exposure_target=.7)
            rows.append(dict(mode=mode,model=r['key'],**result))
            dest=OUT/mode/r['key'];dest.mkdir(exist_ok=True)
            ledger.to_parquet(dest/'ledger.parquet',index=False)
    pd.DataFrame(rows).to_csv(OUT/'comparison.csv',encoding='utf-8-sig',index=False)
    write_json(OUT/'comparison.json',rows)
    write_json(OUT/'validation.json',dict(passed=True,actual_start=base.date.iloc[0],actual_end=base.date.iloc[-1],
        rows=len(base),dataset=str(EVAL_DEST),dataset_sha256=sha(EVAL_DEST/'panel.npz'),
        new_policy_trained=False,benchmark='same BT, initial 80% equal allocation, then hold; all costs included',
        correction='Previous chat compared baseline ending 2025 with RL ending 2026-08; invalid comparison withdrawn'))
    # 本次是基准重评估，不能登记为已训练的新模型。
    import mlflow
    from .archive_helpers import TRACKING,numeric
    mlflow.set_tracking_uri(TRACKING)
    mlflow.set_experiment('881板块RL_v8_等权超额收益')
    with mlflow.start_run(run_name='既有v7完整区间等权超额重评估_非新模型训练') as parent:
        mlflow.set_tags(dict(task='baseline_reassessment',new_policy_trained='false',production_promoted='false'))
        mlflow.log_params(dict(start=base.date.iloc[0],end=base.date.iloc[-1],benchmark='BT_initial80_equal_hold',
            slippage=.005,commission=.0003,minimum_mean_exposure=.7,maximum_drawdown=.3))
        mlflow.log_artifacts(str(OUT),'comparison')
        mlflow.log_artifacts(str(Path(__file__).parent),'implementation')
        for row in rows:
            with mlflow.start_run(run_name=row['mode']+'_'+row['model'],nested=True):
                mlflow.log_metrics(numeric(row));mlflow.log_params(dict(mode=row['mode'],model=row['model']))
        write_json(OUT/'mlflow.json',dict(experiment_id=parent.info.experiment_id,run_id=parent.info.run_id))

if __name__=='__main__':run()
