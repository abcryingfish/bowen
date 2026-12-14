import hashlib
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from 筹码日更增量 import _same_seed,commit_canonical_chip_state

def seed_pair():
    cached=dict(chip=np.array([1.,2.,0.]),last_dt=pd.Timestamp('2026-11-20'),
        base_low=2.,cum_high=9.,cum_low=1.,abs_conc_tail=np.array([2.,3.,4.]),
        origin_date='2020-01-01',invalid_since='')
    state=SimpleNamespace(chip=np.array([1.,2.]),state_date='2026-11-20',chip_base_low=2.,
        cum_high=9.,cum_low=1.,recent_abs_concentration=np.array([3.,4.]),
        chip_origin_date='2020-01-01',chip_invalid_since='')
    return cached,state

def test_seed_accepts_only_equivalent_zero_padding_and_rejects_changed_prefix():
    cached,state=seed_pair()
    assert _same_seed(cached,state)
    cached['chip'][0]=1.1
    assert not _same_seed(cached,state)
    cached,state=seed_pair();state.state_date='2026-11-19'
    assert not _same_seed(cached,state)

@pytest.mark.parametrize('changed',['source','candidate'])
def test_commit_refuses_changed_evidence(tmp_path,changed):
    source=tmp_path/'latest.parquet';candidate=tmp_path/'candidate.parquet'
    source.write_bytes(b'old');candidate.write_bytes(b'new')
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    receipt=dict(source=str(source),candidate=str(candidate),source_sha256=digest(source),
        candidate_sha256=digest(candidate),target='2026-11-23')
    (source if changed=='source' else candidate).write_bytes(b'changed')
    before=source.read_bytes()
    with pytest.raises(ValueError):commit_canonical_chip_state(receipt)
    assert source.read_bytes()==before

def test_commit_publishes_verified_candidate_and_receipt(tmp_path):
    source=tmp_path/'latest.parquet';candidate=tmp_path/'candidate.parquet'
    source.write_bytes(b'old');candidate.write_bytes(b'new')
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    receipt=dict(source=str(source),candidate=str(candidate),source_sha256=digest(source),
        candidate_sha256=digest(candidate),target='2026-11-23')
    commit_canonical_chip_state(receipt)
    assert source.read_bytes()==b'new'
    assert (tmp_path/'chip_incremental_receipt_20261123.json').exists()
