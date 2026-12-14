"""续算规划真正缩小读数范围，缺失证券单独保留初始化窗口。"""
import ast
from pathlib import Path
import pandas as pd
import numpy as np
import pytest


class Cache:
    def __init__(self, values):
        self.values = values

    def before(self, code, write_start):
        day = self.values.get(code)
        return {"last_dt": day} if day and pd.Timestamp(day) < write_start else None


def test_cached_old_missing_new_and_nonstock_have_separate_read_windows():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name=="_split_total_buy_state_plans")
    ns = dict(pd=pd)
    exec(compile(ast.Module(body=[node], type_ignores=[]), "composite_plan", "exec"), ns)
    caches = {key:Cache({"OLD":"2026-11-19", "SUSPENDED":"2026-11-17"}) for key in ("adjusted","no_concentration")}
    plan=dict(bundle="total_buy_signal",codes=["OLD","NEW","ETF","SUSPENDED"],
              query_start=pd.Timestamp("2010-01-01"), plan_start=pd.Timestamp("2026-11-20"),
              plan_end=pd.Timestamp("2026-11-20"),lookback_days=50000,requires_full_history=True)
    plans = ns["_split_total_buy_state_plans"]([plan], caches, {"OLD","NEW","SUSPENDED"})
    mapped = {code:p for p in plans for code in p["codes"]}
    assert mapped["OLD"]["query_start"] == pd.Timestamp("2026-11-20")
    assert mapped["SUSPENDED"]["query_start"] == pd.Timestamp("2026-11-18")
    assert mapped["NEW"]["query_start"] == mapped["ETF"]["query_start"] == pd.Timestamp("2010-01-01")
    assert not mapped["OLD"]["requires_full_history"]
    assert plan["query_start"] == pd.Timestamp("2010-01-01")
    # 同日重跑/历史修复不能把未来种子接到旧日期。
    caches={key:Cache({"OLD":"2026-11-20"}) for key in caches}
    rerun=ns["_split_total_buy_state_plans"]([plan],caches,{"OLD"})
    assert all(p["query_start"]==plan["query_start"] for p in rerun)


def test_short_window_keeps_historical_price_error_qualification():
    source = Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name=="_mask_technical_input_errors")
    ns=dict(pd=pd,np=np,_composite_history_close_errors={"BAD":pd.Timestamp("2026-10-01")})
    exec(compile(ast.Module(body=[node],type_ignores=[]),"mask_cache_tail","exec"),ns)
    frame=pd.DataFrame([[1.,1.]],index=pd.to_datetime(["2026-11-20"]),columns=["BAD","GOOD"])
    result=ns["_mask_technical_input_errors"]("total_buy_signal_adjusted",frame,
        C=frame*10,H=frame*11,L=frame*9,V=frame*100,valid_bar=frame.astype(bool),owners=["total_buy_signal"])
    assert pd.isna(result.iloc[0,0]) and result.iloc[0,1]==1.


def test_canonical_close_plans_keep_nonstock_and_legacy_windows():
    source=Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="_split_canonical_close_plans")
    ns=dict(pd=pd,CLOSE_ALIGNED_FACTOR_KEYS={"mac_total"},CLOSE_ALIGNMENT_START_DATE=pd.Timestamp("2026-11-10"))
    exec(compile(ast.Module(body=[node],type_ignores=[]),"canonical_plan","exec"),ns)
    original=dict(bundle="macd",codes=["STOCK","ETF"],target_keys=["mac_total","other"],
                  query_start=pd.Timestamp("2010-01-01"),plan_start=pd.Timestamp("2026-11-20"),
                  plan_end=pd.Timestamp("2026-11-20"),lookback_days=50000,requires_full_history=True)
    plans=ns["_split_canonical_close_plans"]([original],{"STOCK"})
    direct=next(p for p in plans if p.get("scope")=="stock_canonical_close")
    assert direct["codes"]==["STOCK"] and direct["target_keys"]==["mac_total"]
    assert direct["query_start"]==pd.Timestamp("2026-11-20") and not direct["requires_full_history"]
    assert next(p for p in plans if p["codes"]==["ETF"])["query_start"]==pd.Timestamp("2010-01-01")
    assert next(p for p in plans if p["target_keys"]==["other"])["query_start"]==pd.Timestamp("2010-01-01")
    old={**original,"plan_start":pd.Timestamp("2026-11-09")}
    assert ns["_split_canonical_close_plans"]([old],{"STOCK"})==[old]
    chip={**original,"bundle":"chip_structure"}
    assert ns["_split_canonical_close_plans"]([chip],{"STOCK"})==[chip]
    ns.update(SCOPED_RUN=False,_daily_checkpoint_source_contract=("verified",))
    chip_plans=ns["_split_canonical_close_plans"]([chip],{"STOCK"})
    assert any(p['scope']=='stock_canonical_close' for p in chip_plans if 'scope' in p)
    ns['SCOPED_RUN']=True
    assert ns["_split_canonical_close_plans"]([chip],{"STOCK"})==[chip]


def test_canonical_target_keeps_nulls_and_stops_on_missing_or_unverified_version():
    source=Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="_canonical_target_frames")
    day=pd.Timestamp("2026-11-20")
    canonical=pd.DataFrame([[np.nan,0.]],index=[day],columns=["A","B"])
    ns=dict(pd=pd,_load_aligned_close_bundle=lambda d:{"factor_dfs":{"mac_total":canonical}})
    exec(compile(ast.Module(body=[node],type_ignores=[]),"canonical_output","exec"),ns)
    result=ns["_canonical_target_frames"]({"mac_total"},[day],["B","A","NEW"])
    pd.testing.assert_frame_equal(result["mac_total"],canonical.reindex(columns=["B","A","NEW"]))
    with pytest.raises(ValueError,match="缺少受管因子"):
        ns["_canonical_target_frames"]({"missing"},[day],["A"])
    def reject(day):
        raise ValueError("版本不匹配")
    ns["_load_aligned_close_bundle"]=reject
    with pytest.raises(ValueError,match="版本不匹配"):
        ns["_canonical_target_frames"]({"mac_total"},[day],["A"])


def test_daily_checkpoint_uses_only_requested_factors_own_seed():
    from types import SimpleNamespace
    from 因子热缓存管理 import freeze_factor_payload, run_resumable_factor_batch
    source=Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    nodes=[n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name in
           {"_compute_daily_checkpoint_bundle", "_compute_daily_checkpoint_bundle_uncached"}]
    staged=[];seen=[]
    def cache(value):
        return SimpleNamespace(rows={"A":{"last_dt":"2026-11-19","payload":{"seed":value}}},
            stage=lambda *args:staged.append((value,args)))
    own,unrelated=cache(1),cache(99)
    frame=pd.DataFrame({"A":[10.]},index=pd.to_datetime(["2026-11-20"]))
    def builder(C,initial_states,final_states):
        seen.append(initial_states)
        final_states["A"]={"seed":initial_states["A"]["seed"]}
        return {"factor_dfs":{"wanted":C,"unrelated":C}}
    ns=dict(pd=pd,np=np,_daily_checkpoint_caches={"rsi":{"unrelated":unrelated,"wanted":own}},
        build_rsi_factor_bundle=builder,freeze_factor_payload=freeze_factor_payload,
        run_resumable_factor_batch=run_resumable_factor_batch)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"checkpoint_own_seed","exec"),ns)
    ns["_compute_daily_checkpoint_bundle"]("rsi",O=frame,H=frame,L=frame,C=frame,V=frame,target_factor_keys={"wanted"})
    assert seen==[{"A":{"seed":1}}]
    assert len(staged)==1 and staged[0][0]==1


def test_moving_average_plan_requires_internal_dependency_seeds():
    from types import SimpleNamespace
    source=Path(__file__).with_name('ZXW策略技术因子生成.py').read_text(encoding='utf-8')
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='_split_daily_checkpoint_plans')
    seed={'last_dt':'2026-11-20','payload':{'read_start':'2025-03-06'}}
    cache=lambda row:SimpleNamespace(before=lambda code,date:row)
    stores={'ma_5':cache(seed),'ma_30':cache(seed),'ma_60':cache(None)}
    ns=dict(pd=pd,_daily_checkpoint_caches={'moving_average':stores})
    exec(compile(ast.Module(body=[node],type_ignores=[]),'ma_internal_plan','exec'),ns)
    original=dict(bundle='moving_average',codes=['A'],target_keys=['ma_5'],plan_start=pd.Timestamp('2026-11-23'),
                  query_start=pd.Timestamp('2010-01-01'),requires_full_history=True)
    assert ns['_split_daily_checkpoint_plans']([original])[0]['query_start']==pd.Timestamp('2010-01-01')
    stores['ma_60']=cache(seed)
    assert ns['_split_daily_checkpoint_plans']([original])[0]['query_start']==pd.Timestamp('2025-03-06')
