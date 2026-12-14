"""财报事件缓存按证券失效，NULL/事件可见日期保持原样。"""
from pathlib import Path
import sys
import numpy as np,pandas as pd
sys.path.append(str(Path(__file__).parent))
from 因子热缓存管理 import IndependentFactorState,compute_financial_event_checkpoint

def test_financial_cache_reuses_unchanged_and_recomputes_only_changed_security(tmp_path):
    frame=pd.DataFrame({'htsc_code':['A','B'],'report_date':pd.to_datetime(['2026-09-30']*2),
        'announce_date':pd.to_datetime(['2026-10-30']*2),'x':[2.,np.nan]})
    stores={k:IndependentFactorState(tmp_path,k,'v1') for k in ['p','q']};calls=[]
    def calculate(table,*,factor_keys):
        calls.append(set(table.htsc_code))
        return {k:table[['htsc_code','announce_date','x']].rename(columns={'announce_date':'effective_date','x':'value'}) for k in factor_keys}
    first=compute_financial_event_checkpoint(calculate,[frame],stores,stores,target_date='2026-11-18')
    for store in stores.values():store.commit('2026-11-18',batch_complete=True)
    stores={k:IndependentFactorState(tmp_path,k,'v1') for k in stores}
    second=compute_financial_event_checkpoint(calculate,[frame],stores,stores,target_date='2026-11-19')
    assert calls==[{'A','B'}]
    for key in first:pd.testing.assert_frame_equal(first[key],second[key])
    changed=frame.copy();changed.loc[0,'x']=3
    third=compute_financial_event_checkpoint(calculate,[changed],stores,stores,target_date='2026-11-20')
    assert calls==[{'A','B'},{'A'}]
    assert third['p'].set_index('htsc_code').loc['A','value']==3
    assert pd.isna(third['q'].set_index('htsc_code').loc['B','value'])
    original=stores['q'].path.read_bytes()
    stores['p'].commit('2026-11-20',batch_complete=True)
    assert stores['q'].path.read_bytes()==original
