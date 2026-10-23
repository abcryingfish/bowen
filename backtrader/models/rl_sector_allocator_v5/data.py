"""独立复制生产推理的排序/校准规则，构建明确标记的RL探索快照。"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path
import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
import duckdb

SOURCE = Path('D:/database/sector_peak_valley_ml/retraining/20260917_155739')
DEST = Path('D:/database/sector_rl/881_v3_exposure80')
TRAIN_START = '2017-01-01'
TRAIN_END = '2021-12-31'
KEYS = ['htsc_code', 'time']
HORIZONS = ['ultra_short', '5d', '20d']
TARGETS = [f'delta_{s}_{h}' for h in HORIZONS for s in ('peak', 'valley')]
CORE = ['sideways_volatility', 'relative_strength', 'constituent_breadth', 'leader_diffusion', 'market_state_conditioned']
PROBS = [f'{h}_{s}' for h in HORIZONS for s in ('波谷看涨', '波峰看跌')]


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for x in iter(lambda:f.read(1024*1024),b''):h.update(x)
    return h.hexdigest()


def write_json(path,value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str,allow_nan=False),encoding='utf-8')


def aligned(base,frame):
    a=pd.MultiIndex.from_frame(base[KEYS]);b=pd.MultiIndex.from_frame(frame[KEYS])
    if not a.is_unique or not b.is_unique or len(a)!=len(b):raise ValueError('主键集合不一致或重复')
    pos=b.get_indexer(a)
    if (pos<0).any():raise ValueError('主键缺失')
    return frame.iloc[pos].reset_index(drop=True)


def reconstruct(out):
    groups=sorted(p.stem for p in (SOURCE/'inputs/technical_subgroups_v1').glob('*.parquet'))
    first=pd.read_parquet(SOURCE/'inputs/technical_subgroups_v1'/f'{groups[0]}.parquet').sort_values(['time','htsc_code']).reset_index(drop=True)
    base=first[KEYS+['sector_family']].copy();scores={};hashes={}
    for group in [*groups,*CORE]:
        folder='technical_subgroups_v1' if group in groups else 'factor_groups_v1'
        path=SOURCE/'inputs'/folder/f'{group}.parquet';frame=aligned(base,pd.read_parquet(path));hashes[str(path)]=sha(path)
        matrix=[]
        for target in TARGETS:
            kind='technical_subgroups_v1' if group in groups else 'market_state_group_v1' if group=='market_state_conditioned' else 'core_groups_v1'
            path=SOURCE/'models'/kind
            if kind!='market_state_group_v1':path/=group
            path/=f'{target}.txt';hashes[str(path)]=sha(path)
            model=lgb.Booster(model_file=str(path));features=model.feature_name()
            if any('delta_' in f or 'future_' in f or 'ex_post' in f for f in features):raise ValueError('未来标签进入特征')
            matrix.append(model.predict(frame[features],num_threads=3))
        scores[group]=np.column_stack(matrix)
        print(f'[概率重构] {group}',flush=True)
    rank=lambda v:pd.Series(v).groupby(base.time).rank(pct=True).to_numpy()
    predictions={}
    for ti,target in enumerate(TARGETS):
        path=SOURCE/'models/technical_group_v1'/f'{target}.joblib';hashes[str(path)]=sha(path);obj=joblib.load(path)
        x=pd.DataFrame({f'score_{g}_{target}':rank(scores[g][:,ti]) for g in groups})
        technical=obj['model'].predict(x[obj['features']])
        path=SOURCE/'models/core_blend_oof_selected_v3'/f'{target}.joblib';hashes[str(path)]=sha(path);obj=joblib.load(path)
        x=pd.DataFrame({f'score_{g}_{target}':rank(scores[g][:,ti]) for g in CORE});x[f'score_technical_{target}']=rank(technical)
        predictions[target]=obj['model'].predict(x[obj['features']])
    result=base.copy()
    for h in HORIZONS:
        peak=rank(predictions[f'delta_peak_{h}']);valley=rank(predictions[f'delta_valley_{h}'])
        x=pd.DataFrame({'peak':peak,'valley':valley,'direction':valley-peak,'level':(peak+valley)/2-.5})
        path=SOURCE/'models/state_probability_v2_5class'/f'state_probability_{h}.joblib';hashes[str(path)]=sha(path)
        obj=joblib.load(path);model=obj['model'];v=model.predict_proba(x);classes=list(model.named_steps['logit'].classes_)
        for state in ('波谷看涨','波峰看跌'):result[f'{h}_{state}']=v[:,classes.index(state)]
    test=pd.read_parquet(SOURCE/'predictions/probability_test.parquet')
    check=aligned(test,result[result.time.ge('2023-01-01')])
    error=float(np.max(abs(check[PROBS].to_numpy()-test[PROBS].to_numpy())))
    if error>1e-10:raise ValueError(f'冻结测试概率复现失败{error}')
    result=result[result.htsc_code.str.startswith('881')].copy()
    result['prediction_origin']='final_model_historical_reconstruction'
    result['evaluation_eligible']=False
    result.to_parquet(out/'probabilities.parquet',index=False,compression='zstd')
    return result,hashes,error


def features_for_prices(prices,prob):
    """所有窗口仅向后；板块基准为当日可用板块收益均值，不平均价格点位。"""
    f=prices.sort_values(['htsc_code','time']).copy()
    for n in (1,5,20,60):f[f'return_{n}']=f.groupby('htsc_code').close.pct_change(n,fill_method=None)
    for n in (5,20,60):f[f'vol_{n}']=f.groupby('htsc_code').return_1.transform(lambda x:x.rolling(n,min_periods=n).std(ddof=0))
    benchmark=f.groupby('time').return_1.mean().fillna(0)
    nav=(1+benchmark).cumprod()
    for n in (1,5,20,60):
        b=nav.pct_change(n,fill_method=None) if n>1 else benchmark
        f[f'market_return_{n}']=f.time.map(b)
        f[f'relative_{n}']=f[f'return_{n}']-f[f'market_return_{n}']
    f['market_vol_20']=f.time.map(benchmark.rolling(20,min_periods=20).std(ddof=0))
    f=f.merge(prob[KEYS+PROBS],on=KEYS,how='left',validate='one_to_one')
    for col in PROBS:
        for n in (1,5,20):f[f'{col}_change_{n}']=f.groupby('htsc_code')[col].diff(n)
    cols=[f'return_{n}' for n in (1,5,20,60)]+[f'vol_{n}' for n in (5,20,60)]+[f'relative_{n}' for n in (1,5,20,60)]+PROBS+[f'{c}_change_{n}' for c in PROBS for n in (1,5,20)]
    market=[f'market_return_{n}' for n in (1,5,20,60)]+['market_vol_20']
    return f,cols,market


def build(out=DEST):
    out.mkdir(parents=True,exist_ok=True)
    if (out/'manifest.json').exists():raise ValueError('快照已存在，不覆盖；使用新输出目录')
    prob,hashes,error=reconstruct(out)
    codes=sorted(prob.htsc_code.unique());assert len(codes)==90
    con=duckdb.connect()
    files=sorted(Path('D:/database/index_data_daily').glob('year=*/month=*/merged.parquet'))
    files=[p for p in files if 2015<=int(p.parent.parent.name.split('=')[1])<=2025]
    frames=con.execute("SELECT htsc_code,time,open,high,low,close FROM read_parquet(?) WHERE (htsc_code LIKE '881%' OR htsc_code='000001.SH') AND time>='2015-01-01' AND time<'2026-01-01'",[[str(p) for p in files]]).df()
    frames.time=pd.to_datetime(frames.time).dt.normalize()
    calendar=pd.DatetimeIndex(sorted(frames.loc[frames.htsc_code.eq('000001.SH'),'time'].unique()))
    market=frames[frames.htsc_code.isin(codes)&frames.time.isin(calendar)].copy()
    if market.duplicated(KEYS).any():raise ValueError('行情重复主键')
    if not np.isfinite(market[['open','high','low','close']]).all().all() or (market[['open','close']]<=0).any().any():raise ValueError('非法行情')
    hashes.update({str(p):sha(p) for p in files})
    f,cols,mcols=features_for_prices(market,prob)
    f=f[f.time.ge('2016-01-01')].sort_values(['time','htsc_code']).reset_index(drop=True)
    save_panel(out,f,codes,cols,mcols,hashes,error)


def training_mask(dates,start=TRAIN_START,end=TRAIN_END):
    dates=pd.DatetimeIndex(dates)
    mask=(dates>=pd.Timestamp(start))&(dates<=pd.Timestamp(end))
    if not mask.any():raise ValueError('标准化训练区间没有数据')
    return mask


def save_panel(out,f,codes,cols,mcols,hashes,error,provenance=None):
    f['feature_valid']=np.isfinite(f[cols+mcols]).all(axis=1)
    dates=pd.DatetimeIndex(sorted(f.time.unique()));idx=pd.MultiIndex.from_product([dates,codes],names=['time','htsc_code'])
    panel=f.set_index(['time','htsc_code']).reindex(idx)
    valid=panel.feature_valid.fillna(False).to_numpy(bool).reshape(len(dates),len(codes))
    trade=panel.close.notna().to_numpy().reshape(valid.shape)
    close=panel.close.to_numpy().reshape(valid.shape)
    opens=panel.open.to_numpy().reshape(valid.shape)
    marked=pd.DataFrame(close).ffill().fillna(1.).to_numpy()
    raw=panel[cols].to_numpy().reshape(len(dates),len(codes),len(cols))
    train=training_mask(dates)
    known=raw[train][valid[train]]
    mean=known.mean(axis=0);std=known.std(axis=0);std=np.where(std<1e-8,1.,std)
    norm=np.nan_to_num(np.clip((raw-mean)/std,-8,8),nan=0.,posinf=0.,neginf=0.)
    market_features=f.groupby('time')[mcols].first().reindex(dates).to_numpy()
    mm=np.nanmean(market_features[train],axis=0);ms=np.nanstd(market_features[train],axis=0);ms=np.where(ms<1e-8,1.,ms)
    mn=np.nan_to_num(np.clip((market_features-mm)/ms,-8,8))
    # 快照含valid/trade掩码，填充值只能用于形状/估值，不能让缺失数据参与成交。
    np.savez_compressed(out/'panel.npz',dates=dates.strftime('%Y-%m-%d').to_numpy(dtype='U10'),codes=np.asarray(codes),
        close=marked,open=np.where(trade,opens,marked),trade=trade,valid=valid,features=norm.astype('float32'),
        market=mn.astype('float32'),probabilities=np.nan_to_num(panel[PROBS].to_numpy().reshape(len(dates),len(codes),6)).astype('float32'))
    f.to_parquet(out/'feature_panel.parquet',index=False,compression='zstd')
    write_json(out/'feature_schema.json',dict(sector_features=cols,market_features=mcols,probability_columns=PROBS,codes=codes,
        account_features=['nav_ratio','cash_ratio','exposure','drawdown','max_drawdown','return_1','return_5','return_20','volatility_20','turnover_20','concentration','realized_pnl_ratio','unrealized_pnl_ratio','days_since_peak','episode_mean_exposure','episode_observations_252'],
        position_features=['weight','floating_pnl','holding_days','days_since_trade','last_delta_weight','valid']))
    write_json(out/'normalization.json',dict(train_start=TRAIN_START,train_end=TRAIN_END,sector_mean=mean.tolist(),sector_std=std.tolist(),market_mean=mm.tolist(),market_std=ms.tolist(),clip=8))
    write_json(out/'source_hashes.json',hashes)
    manifest=dict(codes=90,dates=len(dates),start=str(dates[0].date()),end=str(dates[-1].date()),
        frozen_source=str(SOURCE),probability_reproduction_max_error=error,
        missing_price_cells=int((~trade).sum()),invalid_feature_cells=int((~valid).sum()),
        valid_by_year={str(y):int(valid[dates.year==y].sum()) for y in sorted(set(dates.year))},
        historical_reconstruction=True,evaluation_eligible=False,point_in_time_membership=False,
        normalization_train_start=TRAIN_START,normalization_train_end=TRAIN_END,
        training_start=TRAIN_START,training_end=TRAIN_END,pretraining_history_usage='feature_warmup_only',
        derived_from=provenance,data_sha256=sha(out/'panel.npz'),status='complete')
    write_json(out/'manifest.json',manifest);print(json.dumps(manifest,ensure_ascii=False),flush=True)


def renormalize(source,out=DEST):
    """复用已验证的原始特征，重拟合训练段标准化；不覆盖旧快照。"""
    source=Path(source);out=Path(out)
    manifest=json.loads((source/'manifest.json').read_text(encoding='utf-8'))
    validation=json.loads((source/'data_validation.json').read_text(encoding='utf-8'))
    if manifest['status']!='complete' or not validation['passed']:
        raise ValueError('源快照未通过验证')
    if sha(source/'panel.npz')!=manifest['data_sha256']:raise ValueError('源快照哈希不一致')
    hashes=json.loads((source/'source_hashes.json').read_text(encoding='utf-8'))
    for path,digest in hashes.items():
        if sha(path)!=digest:raise ValueError(f'上游源文件变化: {path}')
    schema=json.loads((source/'feature_schema.json').read_text(encoding='utf-8'))
    frame=pd.read_parquet(source/'feature_panel.parquet')
    out.mkdir(parents=True,exist_ok=False)
    shutil.copy2(source/'probabilities.parquet',out/'probabilities.parquet')
    provenance=dict(path=str(source),hashes={name:sha(source/name) for name in
        ('panel.npz','feature_panel.parquet','probabilities.parquet','feature_schema.json','normalization.json')})
    save_panel(out,frame,schema['codes'],schema['sector_features'],schema['market_features'],hashes,
        manifest['probability_reproduction_max_error'],provenance)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,default=DEST)
    parser.add_argument('--renormalize-from',type=Path)
    args=parser.parse_args()
    if args.renormalize_from:renormalize(args.renormalize_from,args.output)
    else:build(args.output)
