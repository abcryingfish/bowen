"""盘后先加载同名历史模块也不能改变V6实盘实现。"""
from pathlib import Path
import os
import subprocess
import sys

def test_realtime_core_uses_qualified_live_modules():
    root=Path(__file__).resolve().parents[1]
    script='''
import importlib, pathlib, sys
root=pathlib.Path.cwd()
sys.path.insert(0,str(root/'ZXW因子'))
for name in ['KDJ因子','MACD因子','均线因子','抄底因子','筹码结构因子']:
    importlib.import_module(name)
from 实盘环境.实时因子 import realtime_factor_core as rt
for fn in [rt.build_kdj_factor_bundle,rt.build_d_class_factor_bundle,rt.build_ma_class_zxw_bundle,
           rt.build_bottom_fishing_factor_bundle,rt._fill_costs_from_chip_py]:
    assert fn.__module__.startswith('实盘环境.实盘因子.'), (fn.__name__,fn.__module__)
from 实盘环境.实盘因子 import 抄底因子 as bottom
from 实盘环境.实盘因子 import MACD因子 as macd
for name,value in vars(bottom).items():
    if callable(value) and getattr(value,'__module__','').endswith('MACD因子'):
        assert value.__module__==macd.__name__, (name,value.__module__)
'''
    env=dict(os.environ,PYTHONIOENCODING='utf-8',ZXW_CHIP_STATE_CACHE='0',ZXW_CHIP_BUNDLE_CACHE='0')
    result=subprocess.run([sys.executable,'-c',script],cwd=root,env=env,capture_output=True,text=True,encoding='utf-8',timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
