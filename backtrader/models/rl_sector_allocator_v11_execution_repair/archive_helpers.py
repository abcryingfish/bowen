import math
from types import SimpleNamespace
import numpy as np
from .mlflow_model import SectorPolicyModel
TRACKING='sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db'

def numeric(values,prefix=''):
    return {prefix+k:float(v) for k,v in values.items() if isinstance(v,(int,float,bool)) and math.isfinite(v)}

def verify(loaded,folder,width):
    direct=SectorPolicyModel();direct.load_context(SimpleNamespace(artifacts={'bundle':str(folder)}))
    rng=np.random.default_rng(29)
    inputs=dict(observation=np.zeros((2,width),np.float32),hidden=np.zeros((2,1,64),np.float32),
        cell=np.zeros((2,1,64),np.float32),episode_start=np.ones(2,bool))
    for step in range(2):
        inputs['observation']=rng.normal(0,.1,(2,width)).astype('float32')
        inputs['episode_start']=np.array([step==0,True])
        expected=direct.predict(None,inputs);actual=loaded.predict(inputs)
        for key in expected:np.testing.assert_allclose(actual[key],expected[key],rtol=1e-7,atol=1e-7)
        inputs.update(hidden=actual['hidden'],cell=actual['cell'])
