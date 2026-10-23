"""归档重复学习的所有检查点，实际加载MLflow模型并核验网页附件。"""
import math
import shutil
import tempfile
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
import numpy as np
import pandas as pd
import mlflow
from mlflow.models import ModelSignature
from mlflow.types import Schema,TensorSpec
from .repeat_training import ROOT,OUT,read
from .data import write_json
from .archive_helpers import TRACKING,numeric,verify
from .mlflow_model import SectorPolicyModel

EXPERIMENT='881板块RL_v7_LSTM_2019至2022重复学习'


def run():
    bundles=read(OUT/'bundles.json');results=read(OUT/'summary.json');assert len(bundles)==8
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient()
    exp=client.get_experiment_by_name(EXPERIMENT)
    eid=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,
        artifact_location=Path('D:/database/sector_peak_valley_ml/models/mlflow_artifacts/rl_lstm_repeat_2019_2022').as_uri())
    path=OUT/'mlflow.json';state=read(path) if path.exists() else dict(experiment_id=eid,children={})
    with mlflow.start_run(run_id=state.get('parent_run_id'),experiment_id=eid,run_name='2019至2022循环训练_2023选择_后期冻结复核') as parent:
        state['parent_run_id']=parent.info.run_id;write_json(path,state)
        mlflow.set_tags(dict(production_promoted='false',historical_reconstruction='true',evaluation_eligible='false',
            validation_selection='2023_only',later_periods_previously_seen='true',seed_robustness='single_seed_screening'))
        mlflow.log_params(dict(train='2019-2022',validation='2023',algorithm='LSTM-PPO',seed=11,
            checkpoints='8192,32768,65536,131072',episode_schedule='one full then two random 252-transition windows',
            commission=.0003,slippage=.005,acceptance_mean_exposure=.70,reward_exposure_target=.80,max_drawdown_target=.30))
        mlflow.log_artifact(str(ROOT/'protocol.json'),'protocol')
        mlflow.log_artifact(str(ROOT/'data_validation.json'),'protocol')
        mlflow.log_artifact(str(ROOT/'fee_boundary_stress.json'),'protocol')
        for name in ('repeat_training.py','repeat_review.py','repeat_archive.py','test_repeat_training.py','test_execution.py','fee_failure_fixture.json','REPEAT_LEARNING.md'):
            mlflow.log_artifact(str(Path(__file__).with_name(name)),'protocol')
        for file in OUT.iterdir():
            if file.is_file() and file.name!='mlflow.json':mlflow.log_artifact(str(file),'research')
        for b in bundles:
            key=b['key'];folder=Path(b['folder']);source=Path(b['source'])
            if state['children'].get(key,{}).get('load_verified'):continue
            with mlflow.start_run(run_id=state['children'].get(key,{}).get('run_id'),experiment_id=eid,run_name=key,nested=True) as child:
                entry=dict(run_id=child.info.run_id);state['children'][key]=entry;write_json(path,state)
                record=dict(tracking_uri=TRACKING,experiment_id=eid,parent_run_id=parent.info.run_id,run_id=child.info.run_id)
                write_json(folder/'mlflow.json',record)
                cfg=read(folder/'training_config.json');width=read(folder/'feature_schema.json')['observation_width']
                mlflow.set_tags(dict(selected_on_2023=str(b['selected']),execution=b['mode'],algorithm='lstm_ppo',
                    input_profile=b['profile'],production_promoted='false',git_commit=cfg['git_commit']))
                params={k:v for k,v in cfg.items() if isinstance(v,(str,int,float,bool))}
                params.update({f'weight_{k}':v for k,v in cfg['input_weights'].items()})
                params.update({f'execution_{k}':v for k,v in cfg['execution'].items()});mlflow.log_params(params)
                for name in ('training_config.json','feature_schema.json','normalization.json','complete.json'):
                    mlflow.log_artifact(str(folder/name),'configuration')
                mlflow.log_artifact(str(source/'episode_history.json'),'full_training_series')
                mlflow.log_artifact(str(source/'checkpoints.json'),'full_training_series')
                points=pd.read_csv(source/'optimization/progress.csv')
                points=points[points['time/total_timesteps']<=b['steps']]
                mlflow.log_text(points.to_csv(index=False),'optimization/progress.csv')
                for point in points.to_dict('records'):
                    values={k.replace('/','_'):float(v) for k,v in point.items() if isinstance(v,(int,float)) and math.isfinite(v)}
                    mlflow.log_metrics(values,step=int(point['time/total_timesteps']))
                for r in results:
                    if r['key']!=key:continue
                    mlflow.log_metrics(numeric(r,r['period']+'_'));mlflow.log_artifacts(r['folder'],'evaluation/'+r['period'])
                signature=ModelSignature(inputs=Schema([
                    TensorSpec(np.dtype('float32'),(-1,width),'observation'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),
                    TensorSpec(np.dtype('float32'),(-1,1,64),'cell'),TensorSpec(np.dtype('bool'),(-1,),'episode_start')]),
                    outputs=Schema([TensorSpec(np.dtype('float32'),(-1,91),'action'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),TensorSpec(np.dtype('float32'),(-1,1,64),'cell')]))
                with tempfile.TemporaryDirectory(prefix='rl_repeat_mlflow_') as temp:
                    temp=Path(temp);bundle=temp/'bundle';bundle.mkdir()
                    for name in ('selected.zip','final.zip','complete.json','training_config.json','feature_schema.json','normalization.json','rng_state.pt','mlflow.json'):
                        shutil.copy2(folder/name,bundle/name)
                    shutil.copytree(folder/'code',bundle/'training_source')
                    code=temp/'models';code.mkdir();(code/'__init__.py').write_text('',encoding='utf-8')
                    shutil.copytree(Path(__file__).parent,code/'rl_sector_allocator_v7_repeat_learning',ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                    requirements=['--extra-index-url https://download.pytorch.org/whl/cpu']+[f'{k}=={v}' for k,v in cfg['dependencies'].items()]+['mlflow','cloudpickle','matplotlib','pyarrow']
                    info=mlflow.pyfunc.log_model(name='sector_repeat_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(bundle)},
                        code_paths=[str(code)],signature=signature,pip_requirements=requirements,
                        metadata=dict(observation='4881 normalized features, weights embedded',state='explicit independent hidden/cell per account',
                            checkpoint_steps=b['steps'],trained_through='2022-12-31',validation='2023'))
                verify(mlflow.pyfunc.load_model(info.model_uri),folder,width)
                entry.update(model_uri=info.model_uri,model_id=info.model_id,load_verified=True)
                record.update(entry);write_json(folder/'mlflow.json',record);write_json(path,state)
                mlflow.log_dict(record,'model_loading.json');mlflow.set_tag('model_load_verified','true')
                print(dict(key=key,**entry),flush=True)
        mlflow.log_dict(state,'mlflow_models.json');mlflow.log_metric('models_load_verified',len(state['children']))
    write_json(path,state)
    verify_delivery(state)


def fetch(url):
    with urlopen(url,timeout=30) as response:
        assert response.status==200
        return response.read()


def verify_delivery(state):
    import json
    client=mlflow.MlflowClient(tracking_uri=TRACKING)
    assert len(state['children'])==8 and all(x['load_verified'] for x in state['children'].values())
    for c in state['children'].values():
        assert client.get_run(c['run_id']).info.status=='FINISHED'
        assert client.get_logged_model(c['model_id']).source_run_id==c['run_id']
        files=client.list_artifacts(c['run_id'],'configuration');assert len(files)==4 and all(f.file_size>0 for f in files)
    report=fetch('http://127.0.0.1:5000/get-artifact?'+urlencode({'path':'research/report.md','run_uuid':state['parent_run_id']}))
    assert report==(OUT/'report.md').read_bytes()
    frontend=[]
    for p in read(OUT/'published.json'):
        item=json.loads(fetch('http://127.0.0.1:8000/api/backtest/history/detail?'+urlencode({'run_tag':p['run_tag']})))['item']
        assert 'LSTM循环学习' in item['strategy_name']
        assert len(item['summary']['板块持仓周期'])>0 and len(item['summary']['年度回测指标'])==3
        for v in p['saved_paths'].values():assert Path(v).is_file()
        for v in item['summary']['审计文件'].values():assert Path(v).is_file()
        frontend.append(p['run_tag'])
    assert len(frontend)==8
    # Fresh process, unrelated working directory: do not accidentally rely on the repository's imported modules.
    script="""
import json,sys,numpy as np,mlflow
mlflow.set_tracking_uri(sys.argv[2])
state=json.load(open(sys.argv[1],encoding='utf-8'))
assert not any('python_venv/backtrader' in p.replace('\\\\','/') for p in sys.path)
rng=np.random.default_rng(17)
for entry in state['children'].values():
    model=mlflow.pyfunc.load_model(entry['model_uri'])
    inputs=dict(observation=rng.normal(0,.1,(2,4881)).astype('float32'),hidden=np.zeros((2,1,64),np.float32),cell=np.zeros((2,1,64),np.float32),episode_start=np.ones(2,bool))
    for step in range(2):
        inputs['episode_start']=np.array([step==0,True])
        result=model.predict(inputs)
        for i in range(2):
            single=model.predict({k:v[i:i+1] for k,v in inputs.items()})
            for key in result:np.testing.assert_allclose(result[key][i:i+1],single[key],rtol=1e-5,atol=1e-6)
        inputs.update(hidden=result['hidden'],cell=result['cell'])
print('8 packages load independently; batched accounts match separate-account inference.')
"""
    with tempfile.TemporaryDirectory(prefix='rl_repeat_clean_load_') as temp:
        check=subprocess.run([sys.executable,'-c',script,str(OUT/'mlflow.json'),TRACKING],cwd=temp,capture_output=True,text=True,encoding='utf-8')
        if check.returncode:raise RuntimeError(check.stdout+'\n'+check.stderr)
        print(check.stdout.strip(),flush=True)
    validation=dict(passed=True,models_verified=8,frontend_records=frontend,mlflow_http_artifact_verified=True,
        fresh_process_load_and_account_isolation_passed=True,
        experiment_id=state['experiment_id'],parent_run_id=state['parent_run_id'])
    write_json(OUT/'delivery_validation.json',validation)
    client.log_artifact(state['parent_run_id'],str(OUT/'delivery_validation.json'),'research')
    print(validation,flush=True)


if __name__=='__main__':run()
