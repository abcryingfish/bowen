"""脱离工程目录逐个新进程加载Logged Model，检查代码包及显式账户状态。"""
import json
import os
import subprocess
import sys
import tempfile
from .experiment import OUT,read
from .data import write_json


def run():
    archive=read(OUT/'mlflow.json');records=[]
    script='''
import json,sys,inspect
import mlflow,numpy as np
mlflow.set_tracking_uri('sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db')
m=mlflow.pyfunc.load_model(sys.argv[1])
x=dict(observation=np.random.default_rng(91).normal(0,.1,(2,3711)).astype('float32'),hidden=np.zeros((2,1,64),'float32'),cell=np.zeros((2,1,64),'float32'),episode_start=np.ones(2,bool))
for step in range(2):
    y=m.predict(x)
    assert y['action'].shape==(2,91) and np.isfinite(y['action']).all()
    assert y['hidden'].shape==y['cell'].shape==(2,1,64)
    x.update(hidden=y['hidden'],cell=y['cell'],episode_start=np.array([False,True]))
print(json.dumps(dict(passed=True,source=inspect.getfile(type(m.unwrap_python_model())))))
'''
    env=os.environ.copy();env.pop('PYTHONPATH',None);env['PYTHONIOENCODING']='utf-8'
    with tempfile.TemporaryDirectory(prefix='rl_v5_isolated_') as cwd:
        for name,entry in archive['children'].items():
            result=subprocess.run([sys.executable,'-c',script,entry['model_uri']],cwd=cwd,env=env,
                capture_output=True,text=True,encoding='utf-8',timeout=120)
            if result.returncode:raise RuntimeError(result.stderr[-6000:])
            check=json.loads(result.stdout.strip().splitlines()[-1])
            assert 'code' in check['source'] and 'rl_sector_allocator_v5' in check['source']
            records.append(dict(name=name,model_uri=entry['model_uri'],**check));print(name,'isolated load passed',flush=True)
    assert len(records)==12
    write_json(OUT/'isolated_model_loading.json',dict(passed=True,models=records))


if __name__=='__main__':run()
