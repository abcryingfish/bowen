"""Authorized source residuals never waive unrelated or changed differences."""
import hashlib
import json
from pathlib import Path
import sys
import pytest

sys.path.append(str(Path(__file__).resolve().parent / '实时因子'))
import realtime_factor_core as rt


def setup_policy(tmp_path, reason='audited_float_tail'):
    evidence = tmp_path / 'proof.json'
    evidence.write_text('{"verified":true}', encoding='utf-8')
    item = {'code':'TEST','factor':'total_buy_signal','snapshot':1.,'recomputed':0.,'reason':reason}
    record = {'status':'audited_user_authorized','formula_version':rt.FACTOR_FORMULA_VERSION,
              'authorization':'user scope', 'items':[item],
              'evidence_files':[{'path':str(evidence),'sha256':hashlib.sha256(evidence.read_bytes()).hexdigest()}]}
    path=tmp_path/'accepted_close_source_residuals.json'
    path.write_text(json.dumps({'dates':{'2026-11-23':record}}),encoding='utf-8')
    return tmp_path/'factor_formula_release.json', evidence, item


@pytest.mark.parametrize('reason',['audited_float_tail','authorized_capital_revision'])
def test_exact_authorized_scope_is_reported(tmp_path,reason):
    manifest,proof,item=setup_policy(tmp_path,reason)
    assert rt._verified_source_residuals('2026-11-23',[('TEST','total_buy_signal',1.,0.)],manifest)==[item]


@pytest.mark.parametrize('difference',[
    ('OTHER','total_buy_signal',1.,0.), ('TEST','mac_total',1.,0.),
    ('TEST','total_buy_signal',0.,1.), ('TEST','total_buy_signal',1.,float('nan'))])
def test_new_or_changed_difference_is_not_accepted(tmp_path,difference):
    manifest,_,_=setup_policy(tmp_path)
    assert rt._verified_source_residuals('2026-11-23',[difference],manifest)==[]


def test_changed_proof_is_rejected(tmp_path):
    manifest,proof,_=setup_policy(tmp_path)
    proof.write_text('changed',encoding='utf-8')
    with pytest.raises(ValueError,match='证据改变'):
        rt._verified_source_residuals('2026-11-23',[('TEST','total_buy_signal',1.,0.)],manifest)


def test_unknown_reason_is_rejected(tmp_path):
    manifest,_,_=setup_policy(tmp_path,'unknown')
    with pytest.raises(ValueError,match='未授权'):
        rt._verified_source_residuals('2026-11-23',[('TEST','total_buy_signal',1.,0.)],manifest)


def test_other_day_and_no_policy_remain_strict(tmp_path):
    manifest,_,_=setup_policy(tmp_path)
    mismatch=[('TEST','total_buy_signal',1.,0.)]
    assert rt._verified_source_residuals('2026-11-24',mismatch,manifest)==[]
    assert rt._verified_source_residuals('2026-11-23',mismatch,None)==[]
