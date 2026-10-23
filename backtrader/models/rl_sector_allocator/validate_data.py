"""从原始特征独立核对已冻结快照与训练标准化边界。"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from .data import DEST, sha, write_json


def validate(path=DEST):
    path=Path(path)
    read=lambda name:json.loads((path/name).read_text(encoding='utf-8'))
    manifest=read('manifest.json');schema=read('feature_schema.json');norm=read('normalization.json')
    raw=pd.read_parquet(path/'feature_panel.parquet')
    train=raw.time.between(norm['train_start'],norm['train_end'])
    known=raw.loc[train&raw.feature_valid,schema['sector_features']].to_numpy()
    mean=known.mean(axis=0);std=known.std(axis=0);std=np.where(std<1e-8,1,std)
    np.testing.assert_allclose(mean,norm['sector_mean'],atol=1e-12)
    np.testing.assert_allclose(std,norm['sector_std'],atol=1e-12)
    market=raw.groupby('time')[schema['market_features']].first()
    mtrain=market.loc[norm['train_start']:norm['train_end']].to_numpy()
    np.testing.assert_allclose(np.nanmean(mtrain,axis=0),norm['market_mean'],atol=1e-12)
    ms=np.nanstd(mtrain,axis=0);ms=np.where(ms<1e-8,1,ms)
    np.testing.assert_allclose(ms,norm['market_std'],atol=1e-12)
    assert sha(path/'panel.npz')==manifest['data_sha256']
    with np.load(path/'panel.npz') as panel:
        assert np.isfinite(panel['features']).all() and np.isfinite(panel['market']).all()
        assert panel['codes'].tolist()==schema['codes']
        old=manifest.get('derived_from')
        if old:
            for name,digest in old['hashes'].items():assert sha(Path(old['path'])/name)==digest
            assert sha(path/'probabilities.parquet')==old['hashes']['probabilities.parquet']
            with np.load(Path(old['path'])/'panel.npz') as prior:
                for key in ('dates','codes','close','open','trade','valid','probabilities'):
                    np.testing.assert_array_equal(panel[key],prior[key])
        gaps=[]
        for j,code in enumerate(panel['codes']):
            starts=np.flatnonzero(panel['trade'][:,j])
            if len(starts) and not panel['trade'][starts[0]:,j].all():gaps.append(str(code))
        assert not gaps
    for name,digest in read('source_hashes.json').items():assert sha(name)==digest
    result=dict(passed=True,training_start=norm['train_start'],training_end=norm['train_end'],
        codes=len(schema['codes']),dates=manifest['dates'],normalization_train_only=True,
        finite_observations=True,source_hashes_verified=True,internal_price_gap_codes=gaps,
        probability_reproduction_max_error=manifest['probability_reproduction_max_error'],
        pretraining_rows_used_for_normalization=0)
    write_json(path/'data_validation.json',result)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':validate()
