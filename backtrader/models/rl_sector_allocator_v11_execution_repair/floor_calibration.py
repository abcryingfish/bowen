"""仅2023验证：对有正超额但仓位不足的检查点测试72%正常目标缓冲。"""
from dataclasses import replace
from pathlib import Path
import shutil
import tempfile
import mlflow
from .research import ROOT,read,behavior_audit,EXPERIMENT
from .training import model_class
from .config import Config
from .data import DEST,sha,write_json
from .environment import Panel
from .evaluation import evaluate
from .mlflow_model import SectorPolicyModel
from .archive_helpers import TRACKING,verify,numeric


def run():
    rows=read(ROOT/'training_summary.json');sources=[r for r in rows if not r.get('execution_calibration')]
    panel=Panel(DEST);mlflow.set_tracking_uri(TRACKING);mlflow.set_experiment(EXPERIMENT)
    results=[]
    for source in sources:
        folder=Path(source['folder'])
        for checkpoint in read(folder/'checkpoints.json'):
            m=checkpoint['metrics']
            if not (.68<=m['mean_exposure']<.7 and m['max_drawdown']<=.3 and m['excess_total_return']>0):continue
            key=source['key']+f"_floor72_step{checkpoint['steps']}"
            if any(r['key']==key for r in rows):continue
            cfg=replace(Config(**read(folder/'training_config.json')['execution']),min_exposure=.72)
            policy=model_class(source['algorithm']).load(folder/f"checkpoint_{checkpoint['steps']}.zip",device='cpu')
            dest=ROOT/'floor_calibration'/key;dest.mkdir(parents=True,exist_ok=True)
            completed=dest/'complete.json'
            if completed.exists() and read(completed).get('load_verified'):
                from .model import PolicyBundle
                saved=read(completed)
                if saved['source_run_id']!=source['run_id']:raise ValueError('校准来源run发生变化')
                PolicyBundle(dest)
                rows.append(saved);write_json(ROOT/'training_summary.json',rows)
                continue
            validation=dest/'validation'
            metrics=evaluate(panel,cfg,'2023-01-01','2023-12-31',policy,validation)
            audit=behavior_audit(validation,panel,cfg)
            metrics.update(exposure_accepted=metrics['mean_exposure']>=.7,
                risk_exposure_accepted=metrics['mean_exposure']>=.7 and metrics['max_drawdown']<=.3)
            with mlflow.start_run(run_name=key,tags={'mlflow.parentRunId':read(ROOT/'mlflow.json')['run_id'],'phase':'execution_calibration_2023','not_retrained':'true'}) as run:
                rid=run.info.run_id
                for name in ('feature_schema.json','normalization.json'):
                    shutil.copy2(folder/name,dest/name)
                shutil.copytree(folder/'code',dest/'code',dirs_exist_ok=True)
                shutil.copy2(folder/f"checkpoint_{checkpoint['steps']}.zip",dest/'selected.zip')
                meta=read(folder/'training_config.json');meta['training_execution']=meta['execution'];meta['execution']=cfg.to_dict()
                meta.update(execution_calibration=dict(validation='2023',normal_floor=.72,source_run=source['run_id'],retrained=False))
                write_json(dest/'training_config.json',meta);write_json(dest/'mlflow.json',dict(run_id=rid,experiment_id=run.info.experiment_id))
                done=dict(**{k:v for k,v in source.items() if k in ('algorithm','mode','seed','cf')},key=key,folder=str(dest),
                    selected_steps=checkpoint['steps'],selected_sha256=sha(dest/'selected.zip'),validation=metrics,
                    execution_calibration=True,source_run_id=source['run_id'],run_id=rid,load_verified=False)
                write_json(dest/'complete.json',done)
                from .model import PolicyBundle
                PolicyBundle(dest)
                mlflow.log_params(dict(normal_floor=.72,original_floor=.7,source_run=source['run_id'],source_steps=checkpoint['steps'],retrained=False,selection='2023 only'))
                mlflow.log_metrics(numeric(metrics,'validation_'))
                signature=mlflow.models.get_model_info(source['model_uri']).signature
                with tempfile.TemporaryDirectory(prefix='rl10_floor_') as tmp:
                    modules=Path(tmp)/'models';modules.mkdir();(modules/'__init__.py').write_text('')
                    shutil.copytree(Path(__file__).parent,modules/Path(__file__).parent.name,ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                    logged=mlflow.pyfunc.log_model(name='position_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(dest)},code_paths=[str(modules)],signature=signature,
                        pip_requirements=['mlflow','numpy','pandas','torch','gymnasium','stable-baselines3','sb3-contrib','backtrader','pyarrow'])
                verify(mlflow.pyfunc.load_model(logged.model_uri),dest,panel.n*57+25)
                done.update(model_uri=logged.model_uri,load_verified=True);write_json(dest/'complete.json',done)
                mlflow.log_artifacts(str(dest),'calibration_bundle')
                rows.append(done);results.append(done);write_json(ROOT/'training_summary.json',rows)
                print(dict(floor_calibration=key,return_=metrics['total_return'],exposure=metrics['mean_exposure'],excess=metrics['excess_total_return']),flush=True)
    write_json(ROOT/'floor_calibration_results.json',[r for r in rows if r.get('execution_calibration')])
