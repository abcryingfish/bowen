"""动态极值优化必须与原始顺序扫描逐位一致，包括NaN、无穷与有符号零。"""
import importlib
import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.append(str(Path(__file__).resolve().parent))
mac=importlib.import_module("MACD因子")

@pytest.mark.parametrize("rows",[0,1,7,32,129,1301])
@pytest.mark.parametrize("minimum",[True,False])
def test_exact_dynamic_extrema(rows,minimum):
    rng=np.random.default_rng(120)
    values=rng.integers(-5,6,size=(rows,8)).astype(float)
    if rows:
        values[::3,0]=np.nan
        values[:,1]=np.nan
        values[::5,2]=np.inf
        values[::7,3]=-np.inf
        values[:,4]=0.;values[::2,4]=-0.
    windows=rng.integers(-1,max(2,rows*2),size=values.shape,dtype=np.int64)
    windows[:,5]=3;windows[:,6]=7;windows[:,7]=16
    expected=np.full_like(values,np.nan)
    for c in range(values.shape[1]):
        for r in range(rows):
            best=np.nan
            for value in values[max(0,r-max(1,int(windows[r,c]))+1):r+1,c]:
                if not np.isnan(value) and (np.isnan(best) or (value<best if minimum else value>best)):
                    best=value
            expected[r,c]=best
    result=mac._llv_numba(values,windows) if minimum else mac._hhv_numba(values,windows)
    np.testing.assert_array_equal(result,expected)
    np.testing.assert_array_equal(np.signbit(result[expected==0]),np.signbit(expected[expected==0]))
