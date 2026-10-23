"""将进行中的训练快照与已验收检查点同步MLflow，最终沿用同一父run。"""
import json
from pathlib import Path
import time
import math
import pandas as pd
import mlflow
from .repeat_training import ROOT,OUT,read,STEPS
from .data import write_json
from .archive_helpers import TRACKING,numeric

EXPERIMENT='881板块RL_v8_等权超额收益'


def sync():
    OUT.mkdir(exist_ok=True);client=mlflow.MlflowClient(tracking_uri=TRACKING)
    exp=client.get_experiment_by_name(EXPERIMENT)
    eid=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,
        artifact_location=Path('D:/database/sector_peak_valley_ml/models/mlflow_artifacts/rl_v8_excess_2019_2022').as_uri())
    state_path=OUT/'mlflow.json'
    state=read(state_path) if state_path.exists() else dict(experiment_id=eid,children={})
    if not state.get('parent_run_id'):
        parent=client.create_run(eid,tags={'mlflow.runName':'2019至2022循环训练_2023选择_后期冻结复核','phase':'training',
            'production_promoted':'false','validation_selection':'2023_only','historical_reconstruction':'true'})
        state['parent_run_id']=parent.info.run_id;write_json(state_path,state)
        client.log_artifact(parent.info.run_id,str(ROOT/'protocol.json'),'protocol')
    rid=state['parent_run_id']
    for mode in ('next_open','close'):
        folder=ROOT/mode/'seed_11';progress=folder/'progress.json'
        if not progress.exists():continue
        try:p=read(progress)
        except (json.JSONDecodeError,PermissionError):continue
        client.log_dict(rid,p,f'live/{mode}/progress.json')
        client.log_metric(rid,f'{mode}_training_steps',p['steps'],step=p['steps'])
        client.log_metric(rid,f'{mode}_training_episodes',p['episodes'],step=p['steps'])
        points=folder/'optimization/progress.csv'
        if points.exists():
            try:frame=pd.read_csv(points)
            except pd.errors.ParserError:continue
            client.log_text(rid,frame.to_csv(index=False),f'live/{mode}/optimization.csv')
            watermark=state.get('live_steps',{}).get(mode,0)
            for row in frame[frame['time/total_timesteps']>watermark].to_dict('records'):
                step=int(row['time/total_timesteps'])
                for key,value in row.items():
                    if key.startswith('train/') and isinstance(value,(int,float)) and math.isfinite(value):
                        client.log_metric(rid,f"{mode}_{key.replace('/','_')}",value,step=step)
            state.setdefault('live_steps',{})[mode]=int(frame['time/total_timesteps'].max())
        checkpoints=folder/'checkpoints.json'
        if checkpoints.exists():
            for c in read(checkpoints):
                key=f"{mode}_{c['steps']}"
                if key in state.get('live_checkpoints',[]):continue
                client.log_dict(rid,c,f"live/{mode}/checkpoint_{c['steps']}.json")
                for name,value in numeric(c['metrics']).items():client.log_metric(rid,f'{mode}_validation_2023_{name}',value,step=c['steps'])
                client.log_artifact(rid,str(folder/f"checkpoint_{c['steps']}.zip"),f"live/{mode}/checkpoints")
                for name in ('training_config.json','feature_schema.json','normalization.json'):
                    client.log_artifact(rid,str(folder/name),f'live/{mode}/configuration')
                state.setdefault('live_checkpoints',[]).append(key)
        client.log_artifact(rid,str(folder/'episode_history.json'),f'live/{mode}')
    write_json(state_path,state)
    print(dict(experiment_id=eid,parent_run_id=rid,steps=state.get('live_steps'),checkpoints=state.get('live_checkpoints')),flush=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--watch',action='store_true');args=parser.parse_args()
    while True:
        sync()
        if not args.watch or (ROOT/'summary.json').exists():break
        time.sleep(45)
