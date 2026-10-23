# -*- coding: utf-8 -*-
"""只读日线：涨跌贡献集中度、连续爆发程度与趋势效率，独立描述性研究。"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
DATA=Path('D:/database')
DEFAULT_OUTPUT=ROOT/'outputs/daily_return_path_research_20260929_audited'
WINDOWS=(20,60,120)
EPS=1e-12


def write_json(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str,allow_nan=False),encoding='utf-8')


def signature(paths):
    h=hashlib.sha256()
    for path in paths:
        st=path.stat();h.update(f'{path.as_posix()}|{st.st_size}|{st.st_mtime_ns}\n'.encode('utf-8'))
    return h.hexdigest()


def safe_ratio(a,b):
    return np.divide(a,b,out=np.full_like(a,np.nan,dtype=float),where=b>0)


def adjustment_anomaly(g,factor_ratio):
    """大幅复权收益同时伴随大幅因子变动，隔离待核对，不猜测真实收益。"""
    return np.isfinite(g)&(np.abs(np.expm1(g))>.30)&(np.abs(np.log(factor_ratio))>np.log(1.1))


def metrics(g):
    """二维数组：每行一个完整收益窗口。正负贡献分别除以同方向总对数变化。"""
    g=np.asarray(g,dtype=float).copy()
    if g.ndim!=2 or g.shape[1]<2 or not np.isfinite(g).all():
        raise ValueError('必须输入至少2列、全部有限的窗口收益矩阵')
    g[np.abs(g)<EPS]=0.
    n=g.shape[1];k=max(1,math.ceil(n*.1));burst=min(5,n)
    up=np.maximum(g,0.);down=np.maximum(-g,0.)
    u=up.sum(axis=1);d=down.sum(axis=1);net=g.sum(axis=1)
    result=dict(total_return=np.expm1(net),net_log_return=net,up_log_sum=u,down_log_sum=d,
                up_day_fraction=(g>0).mean(axis=1),down_day_fraction=(g<0).mean(axis=1),
                efficiency=np.nan_to_num(safe_ratio(np.abs(net),u+d),nan=0.))
    for side,part,total in [('up',up,u),('down',down,d)]:
        ranked=np.sort(part,axis=1)[:,::-1]
        top=ranked[:,:k].sum(axis=1)
        cs=np.cumsum(ranked,axis=1)
        n50=(cs<(total[:,None]*.5*(1-1e-12))).sum(axis=1)+1
        n50=np.where(total>EPS,n50,np.nan)
        prefix=np.column_stack([np.zeros(len(g)),np.cumsum(part,axis=1)])
        burst_sum=np.max(prefix[:,burst:]-prefix[:,:-burst],axis=1)
        longest=np.zeros(len(g),dtype=int);run=longest.copy()
        for j in range(n):
            run=np.where(part[:,j]>EPS,run+1,0);longest=np.maximum(longest,run)
        result.update({f'{side}_top10_share':safe_ratio(top,total),
                       f'{side}_top5_share':safe_ratio(ranked[:,:min(5,n)].sum(axis=1),total),
                       f'{side}_top1_share':safe_ratio(ranked[:,0],total),
                       f'{side}_effective_days':safe_ratio(total**2,(part**2).sum(axis=1)),
                       f'{side}_n50_days':n50,
                       f'{side}_burst5_share':safe_ratio(burst_sum,total),
                       f'{side}_longest_run':longest})
        result[f'return_without_top_{side}']=np.expm1(net-top if side=='up' else net+top)
    # 线性拟合包含窗口起点，截距自由；平盘方差为0，R²留空。
    levels=np.column_stack([np.zeros(len(g)),np.cumsum(g,axis=1)])
    x=np.arange(n+1,dtype=float);x-=x.mean();centered=levels-levels.mean(axis=1)[:,None]
    cross=centered@x
    result['trend_r2']=safe_ratio(cross**2,np.sum(centered**2,axis=1)*np.sum(x*x))
    result['trend_r2']=np.clip(result['trend_r2'],0.,1.)
    # 对数和与逐日复利应完全一致；集中度与连续5日集中度边界。
    assert np.allclose(np.expm1(net),np.prod(np.exp(g),axis=1)-1,rtol=1e-9,atol=1e-11)
    for side,total in [('up',u),('down',d)]:
        a=result[f'{side}_top10_share'];valid=total>EPS
        assert np.all(a[valid]>=k/n-1e-10) and np.all(a[valid]<=1+1e-10)
        assert np.all(result[f'{side}_burst5_share'][valid]<=result[f'{side}_top5_share'][valid]+1e-10)
    return pd.DataFrame(result)


def prepare(output):
    daily=sorted(p for p in (DATA/'stock_basic_data_daily').glob('year=*/month=*/merged.parquet') if int(p.parent.parent.name.split('=')[1])>=2018)
    raw=sorted((DATA/'stock_adj_daily_raw').glob('year=*/month=*/merged.parquet'))
    long_adj=sorted(p for p in (DATA/'stock_adj_daily/adj_factor_daily').glob('year=*/month=*/merged.parquet') if int(p.parent.parent.name.split('=')[1])>=2018)
    inputs=daily+raw+long_adj;before=signature(inputs)
    con=duckdb.connect();con.execute('SET threads=4');con.execute("SET memory_limit='5GB'")
    con.execute("""CREATE TABLE daily AS SELECT htsc_code,cast(time AS DATE) date,open,close,volume
        FROM read_parquet(?,union_by_name=true)
        WHERE regexp_full_match(htsc_code,'[0-9]{6}\\.(SZ|SH|BJ)') AND time<=TIMESTAMP '2026-09-29'""",[[str(p) for p in daily]])
    duplicates=con.execute('SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM daily GROUP BY ALL HAVING n>1)').fetchone()[0]
    assert duplicates==0
    con.execute('CREATE TABLE raw_events AS SELECT htsc_code,cast(event_date AS DATE)+1 date,dr FROM read_parquet(?,union_by_name=true) WHERE dr>0',[[str(p) for p in raw]])
    assert con.execute('SELECT count(*) FROM (SELECT htsc_code,date,count(*) n FROM raw_events GROUP BY ALL HAVING n>1)').fetchone()[0]==0
    con.execute('CREATE TABLE events AS SELECT htsc_code,date,exp(sum(ln(dr)) OVER (PARTITION BY htsc_code ORDER BY date)) adj FROM raw_events')
    con.execute('CREATE TABLE panel AS SELECT d.*,coalesce(e.adj,1.) adj FROM daily d ASOF LEFT JOIN events e ON d.htsc_code=e.htsc_code AND d.date>=e.date')
    con.execute('CREATE TABLE market_dates AS SELECT date,row_number() OVER (ORDER BY date) di FROM (SELECT DISTINCT date FROM daily)')
    con.execute('CREATE TABLE joined AS SELECT p.*,m.di,a.adj_factor FROM panel p JOIN market_dates m USING(date) LEFT JOIN read_parquet(?,union_by_name=true) a ON p.htsc_code=a.htsc_code AND p.date=a.time',[[str(p) for p in long_adj]])
    con.execute('''CREATE TABLE lagged AS SELECT *,lag(close) OVER w prev_close,lag(adj) OVER w prev_adj,
        lag(adj_factor) OVER w prev_adj_factor,lag(di) OVER w prev_di,
        row_number() OVER w history_rows FROM joined WINDOW w AS (PARTITION BY htsc_code ORDER BY date)''')
    con.execute('''CREATE TABLE returns AS SELECT *,CASE WHEN close>0 AND prev_close>0 AND volume>0
        AND di=prev_di+1 AND history_rows>20 THEN ln(close/prev_close)+ln(adj/prev_adj) END g
        FROM lagged''')
    audit=con.execute('''SELECT count(*) price_rows,count(DISTINCT htsc_code) securities,min(date) first_date,max(date) last_date,
        count(g) valid_return_rows,count(*) FILTER(WHERE g IS NULL) excluded_return_rows,
        count(*) FILTER(WHERE g IS NOT NULL AND adj_factor>0 AND prev_adj_factor>0) adjustment_comparisons,
        max(abs(ln(adj/prev_adj)-ln(adj_factor/prev_adj_factor))) adjustment_log_error,
        count(*) FILTER(WHERE abs(g)>ln(2.)) over_100pct_log_move_rows
        FROM returns WHERE date>=DATE '2019-01-01' ''').df().iloc[0].to_dict()
    assert audit['adjustment_log_error']<1e-8,audit
    audit['exchange_counts']=con.execute("SELECT right(htsc_code,2) exchange,count(DISTINCT htsc_code) n FROM returns WHERE date>=DATE '2019-01-01' GROUP BY 1").df().to_dict('records')
    assert signature(inputs)==before,'读取期间生产源发生变化，请用稳定快照重新运行'
    audit['source_signature']=before;audit['duplicates']=duplicates
    audit['adjustment_method']='raw event dr cumulative, effective event_date+1; no prior event => factor1; ratio crosschecked with daily adjustment table'
    frame=con.execute("SELECT htsc_code,date,g FROM returns WHERE date>=DATE '2019-01-01' ORDER BY date,htsc_code").df()
    events=con.execute("""SELECT htsc_code,date,close,prev_close,adj/prev_adj factor_ratio,g
        FROM returns WHERE date>=DATE '2019-01-01' AND g IS NOT NULL
        AND abs(exp(g)-1)>.30 AND abs(ln(adj/prev_adj))>ln(1.1) ORDER BY date,htsc_code""").df()
    events['raw_return']=events.close/events.prev_close-1
    events['adjusted_return']=np.expm1(events.g)
    events.to_csv(output/'quarantined_adjustment_events.csv',index=False,encoding='utf-8-sig')
    event_keys=pd.MultiIndex.from_frame(events[['date','htsc_code']])
    frame_keys=pd.MultiIndex.from_frame(frame[['date','htsc_code']])
    quarantined=frame_keys.isin(event_keys)
    frame.loc[quarantined,'g']=np.nan
    audit['quarantined_adjustment_return_rows']=int(quarantined.sum())
    audit['valid_return_rows_after_quarantine']=int(frame.g.notna().sum())
    audit['anomaly_rule']='abs(adjusted simple return)>30% AND abs(log(adj/prev_adj))>log(1.1); exclude affected windows without guessing a corrected return'
    matrix=frame.pivot(index='date',columns='htsc_code',values='g').sort_index()
    matrix.to_parquet(output/'daily_log_returns.parquet',compression='zstd')
    con.close();write_json(output/'data_audit.json',audit)
    print('Daily source audit:',json.dumps(audit,ensure_ascii=False,default=str),flush=True)
    return matrix,audit


def analyze(matrix,output):
    values=matrix.to_numpy();dates=pd.DatetimeIndex(matrix.index);codes=matrix.columns.to_numpy()
    parts=[];latest=[];coverage=[]
    for n in WINDOWS:
        nblocks=len(dates)//n
        for block in range(nblocks):
            start=block*n;stop=start+n
            g=values[start:stop].T;valid=np.isfinite(g).all(axis=1)
            coverage.append(dict(window=n,start_date=dates[start],end_date=dates[stop-1],active_symbols=int(np.isfinite(g).any(axis=1).sum()),valid_symbols=int(valid.sum())))
            f=metrics(g[valid]);f.insert(0,'htsc_code',codes[valid]);f.insert(1,'window',n)
            f.insert(2,'start_date',dates[start]);f.insert(3,'end_date',dates[stop-1]);parts.append(f)
        g=values[-n:].T;valid=np.isfinite(g).all(axis=1)
        f=metrics(g[valid]);f.insert(0,'htsc_code',codes[valid]);f.insert(1,'window',n)
        f.insert(2,'start_date',dates[-n]);f.insert(3,'end_date',dates[-1]);latest.append(f)
        print('Calculated',n,'day non-overlapping blocks:',nblocks,flush=True)
    windows=pd.concat(parts,ignore_index=True);last=pd.concat(latest,ignore_index=True)
    windows.to_parquet(output/'window_metrics.parquet',index=False,compression='zstd')
    last.to_parquet(output/'latest_metrics.parquet',index=False,compression='zstd')
    last.to_csv(output/'latest_metrics.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(coverage).to_csv(output/'coverage.csv',index=False,encoding='utf-8-sig')
    summaries=[];yearly=[];sensitivity=[]
    for n,g in windows.groupby('window'):
        for side,subset in [('up',g[g.total_return>EPS]),('down',g[g.total_return<-EPS])]:
            key=side+'_top10_share';eff=side+'_effective_days';n50=side+'_n50_days'
            perstock=subset.groupby('htsc_code')[key].mean()
            rec=dict(window=int(n),side=side,stock_windows=len(subset),securities=subset.htsc_code.nunique(),
                top10_share_median=float(subset[key].median()),top10_share_mean=float(subset[key].mean()),
                top10_share_q25=float(subset[key].quantile(.25)),top10_share_q75=float(subset[key].quantile(.75)),
                top10_share_stock_equal_mean=float(perstock.mean()),
                top5_share_median=float(subset[side+'_top5_share'].median()),
                burst5_share_median=float(subset[side+'_burst5_share'].median()),
                effective_days_median=float(subset[eff].median()),n50_days_median=float(subset[n50].median()),
                efficiency_median=float(subset.efficiency.median()),trend_r2_median=float(subset.trend_r2.median()),
                dominant_gt50_fraction=float((subset[key]>.5).mean()),
                removal_flips_net_fraction=float((subset['return_without_top_'+side]<=0).mean() if side=='up' else (subset['return_without_top_'+side]>=0).mean()))
            summaries.append(rec)
            for year,yg in subset.groupby(subset.end_date.dt.year):
                yearly.append(dict(window=int(n),side=side,year=int(year),stock_windows=len(yg),
                                   top10_share_median=float(yg[key].median()),dominant_gt50_fraction=float((yg[key]>.5).mean()),efficiency_median=float(yg.efficiency.median())))
            for threshold in [.4,.5,.6]:
                meaningful=subset[np.abs(subset.total_return)>=.05]
                sensitivity.append(dict(window=int(n),side=side,threshold=threshold,
                    dominant_fraction=float((subset[key]>threshold).mean()),
                    meaningful_windows=len(meaningful),meaningful_move_dominant_fraction=float((meaningful[key]>threshold).mean())))
    summary=pd.DataFrame(summaries);summary.to_csv(output/'summary.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(yearly).to_csv(output/'yearly.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(sensitivity).to_csv(output/'threshold_sensitivity.csv',index=False,encoding='utf-8-sig')
    return windows,last,summary


def validate(matrix,windows,latest,output,audit):
    rng=np.random.default_rng(20260929);sample=windows.iloc[rng.choice(len(windows),min(240,len(windows)),replace=False)]
    checks=0
    for row in sample.itertuples(index=False):
        g=matrix.loc[row.start_date:row.end_date,row.htsc_code].to_numpy().copy();g[np.abs(g)<EPS]=0.
        n=len(g);assert n==row.window;assert np.isfinite(g).all()
        total=sum(float(x) for x in g);u=[x for x in g if x>0];d=[-x for x in g if x<0]
        assert np.isclose(np.expm1(total),row.total_return,rtol=1e-10,atol=1e-12)
        for side,a in [('up',u),('down',d)]:
            if not a: assert np.isnan(getattr(row,side+'_top10_share'));continue
            ranked=sorted(a,reverse=True);gross=sum(a);k=math.ceil(.1*n)
            assert np.isclose(sum(ranked[:k])/gross,getattr(row,side+'_top10_share'),atol=1e-12)
            assert np.isclose(gross*gross/sum(x*x for x in a),getattr(row,side+'_effective_days'),atol=1e-10)
            acc=0.;count=0
            for x in ranked:
                acc+=x;count+=1
                if acc>=gross*.5*(1-1e-12): break
            assert count==getattr(row,side+'_n50_days')
            sign=1 if side=='up' else -1
            burst=max(sum(max(sign*x,0.) for x in g[j:j+5]) for j in range(n-4))/gross
            assert np.isclose(burst,getattr(row,side+'_burst5_share'),atol=1e-12)
        assert np.isclose(abs(total)/sum(abs(x) for x in g) if any(g) else 0.,row.efficiency,atol=1e-12)
        checks+=1
    for n,df in windows.groupby('window'):
        dates=df[['start_date','end_date']].drop_duplicates().sort_values('start_date')
        assert (dates.start_date.iloc[1:].to_numpy()>dates.end_date.iloc[:-1].to_numpy()).all()
        assert not df.duplicated(['htsc_code','end_date']).any()
    for n,f in latest.groupby('window'):
        assert f.end_date.nunique()==1 and pd.Timestamp(f.end_date.iloc[0])==matrix.index[-1]
    result=dict(passed=True,independent_window_checks=checks,nonoverlap_verified=True,
        log_compounding_verified=True,concentration_bounds_verified=True,latest_dates_verified=True,
        adjustment_reference_error=audit['adjustment_log_error'],source_duplicates=audit['duplicates'],
        window_rows=len(windows),latest_rows=len(latest),script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    write_json(output/'validation.json',result)
    return result


def render(output,windows,latest,summary,audit,validation):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    plt.rcParams['font.sans-serif']=['Microsoft YaHei','SimHei','DejaVu Sans'];plt.rcParams['axes.unicode_minus']=False
    fig,axes=plt.subplots(2,2,figsize=(13,9))
    colors={'up':'#cc554c','down':'#25957b'}
    for side,label in [('up','盈利窗口：上涨贡献'),('down','亏损窗口：下跌贡献')]:
        q=summary[summary.side==side].sort_values('window');x=np.arange(len(q))+(0 if side=='up' else .36)
        axes[0,0].bar(x,q.top10_share_median,width=.34,color=colors[side],label=label)
        axes[0,1].plot(q.window,q.dominant_gt50_fraction,marker='o',color=colors[side],label=label)
    axes[0,0].set_xticks(np.arange(3)+.18,['20日','60日','120日']);axes[0,0].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0,0].set_title('最大10%交易日的同方向贡献占比（中位数）');axes[0,0].legend(fontsize=9)
    axes[0,1].set_title('最大10%交易日贡献超过一半的窗口比例');axes[0,1].set_xticks(WINDOWS);axes[0,1].yaxis.set_major_formatter(PercentFormatter(1))
    sixty=windows[windows.window==60]
    for side,label in [('up','盈利窗口'),('down','亏损窗口')]:
        f=sixty[sixty.total_return>EPS] if side=='up' else sixty[sixty.total_return<-EPS]
        axes[1,0].hist(f[side+'_top10_share'],bins=np.linspace(0,1,41),density=True,histtype='step',linewidth=2,color=colors[side],label=label)
    axes[1,0].set_title('60日：上涨/下跌集中度分布');axes[1,0].xaxis.set_major_formatter(PercentFormatter(1));axes[1,0].legend()
    synthetic=np.zeros((3,60));synthetic[0,29]=np.log(1.2);synthetic[1,27:32]=np.log(1.2)/5;synthetic[2,:]=np.log(1.2)/60
    syn=metrics(synthetic)
    for i,label in enumerate(['1天拉升','连续5天拉升','60天均匀上涨']):
        levels=np.exp(np.r_[0.,np.cumsum(synthetic[i])])-1
        axes[1,1].plot(range(61),levels,label=f'{label}；集中度 {syn.up_top10_share.iloc[i]:.0%}')
    axes[1,1].set_title('相同涨幅+20%，收益形成过程不同（示意）');axes[1,1].yaxis.set_major_formatter(PercentFormatter(1));axes[1,1].legend(fontsize=9)
    for ax in axes.flat: ax.grid(alpha=.2)
    fig.suptitle('全市场日线：涨跌由少数大幅波动日贡献，还是逐日积累？',fontsize=15)
    fig.text(.5,.01,'2019年以来本地沪深样本；复权对数收益；非重叠窗口；同方向贡献不等于净利润贡献',ha='center',fontsize=10)
    fig.tight_layout(rect=(0,.025,1,.96));fig.savefig(output/'market_path_summary.png',dpi=170);plt.close(fig)
    main=summary[['window','side','stock_windows','top10_share_median','effective_days_median','n50_days_median','efficiency_median','dominant_gt50_fraction','removal_flips_net_fraction']].copy()
    for c in ['top10_share_median','efficiency_median','dominant_gt50_fraction','removal_flips_net_fraction']: main[c]=main[c].map(lambda x:f'{x:.2%}')
    main.side=main.side.map({'up':'盈利窗口','down':'亏损窗口'})
    main.columns=['窗口','方向','股票窗口数','最大10%日贡献中位数','有效贡献天数中位数','贡献一半所需天数','趋势效率中位数','集中度>50%占比','去掉关键日后盈亏反转占比']
    definitions=[
        ('总收益','exp(sum(g))-1','g=log(复权收盘/前日复权收盘)，避免把简单收益相加。'),
        ('上涨/下跌集中度','最大ceil(10%×N)个正/负对数变化之和 ÷ 全部同方向对数变化之和','越大越依赖少数日；正负分别计算，不能除以接近0的净收益。'),
        ('有效贡献天数','(同方向变化总和)^2 ÷ 同方向变化平方和','例如60日上涨主要相当于5天贡献，数值约5；均匀贡献60天则为60。'),
        ('一半贡献天数','将同方向变化从大到小排序，累计达到50%所需最少天数','不是连续天数；小表示集中。'),
        ('连续5日贡献占比','最大连续5个市场交易日的同方向贡献 ÷ 全部同方向贡献','与最大5日集中度搭配，区分集中连涨/连跌与零散爆发。'),
        ('趋势效率','abs(sum(g)) ÷ sum(abs(g))','0到1；越大方向越一致，但一次大涨后横盘也可能是1，必须与集中度配合。'),
        ('趋势拟合R²','窗口内累计对数价格对时间的线性回归R²','衡量接近直线程度；平盘留空，单独不能证明缓慢上涨。'),
        ('去关键日收益','将最大若干正/负日收益置0后重新复利','纯事后描述，不是可实施择时策略，且不能据此预测未来。'),
    ]
    defs=pd.DataFrame(definitions,columns=['指标','算法','解读'])
    notes=[
        '主样本从2019-01-02开始，20/60/120交易日按统一市场日历切成非重叠窗口；每种窗口末尾不足一段的尾部不计入历史汇总，但最新逐股指标包含最新完整窗口。',
        '每个股票窗口等权；另输出每只股票先平均再跨股票平均，避免长期上市股票多窗口权重影响。跨股票同期样本相关，未将窗口数当作独立样本数量或报告显著性。',
        '盈利与亏损按窗口累计收益正负分别统计。另提供净涨跌幅绝对值>=5%及集中度40%/50%/60%阈值敏感性，不把阈值当作市场规律或已验证选股规则。',
        '只使用相邻市场交易日、有效正价格、当日有成交的日收益；前20条可见历史记录不计；有缺日或停牌的窗口剔除，不前向填充为0，首个可见报价不当上市首日收益。',
        '复权使用原始事件累计dr，事件日的下一自然日生效；无历史事件时因子1。与生产日频复权因子的相邻比例交叉核对，避免缺失长表直接导致新股遗漏或除权假暴跌。',
        '隔离同时出现绝对复权收益>30%及复权因子对数变化>log(1.1)的记录。发现1条：603363.SH于2024-12-26，原始收盘跌2.91%，因子放大3倍后被计算为涨191.27%。真实经济收益未确认，受影响窗口剔除，原行情和复权库不改；它不能作为股价突然拉升的证据。',
        '本地为沪深样本（含证券代码302和689），无北交所行情，历史退市股覆盖不完整，存在幸存者偏差。日线只能识别日际集中，无法断定某根日K内部是瞬间跳涨还是全天缓慢上行。',
        '上涨/下跌贡献指正/负对数变化的总量，不等于净利润。高集中与高趋势效率可以同时出现；收益形成方式和未来是否值得买是两个问题。',
        '本次为价格路径描述，不是交易账户回测，不计算手续费、不设涨跌停拒单，也不把关键日去除结果视为可成交收益。',
    ]
    image=base64.b64encode((output/'market_path_summary.png').read_bytes()).decode('ascii')
    html=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>全市场涨跌路径研究</title><style>body{{max-width:1300px;margin:30px auto;padding:0 24px;font:15px/1.75 "Microsoft YaHei",sans-serif;color:#24334a}}img{{width:100%}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:7px;border-bottom:1px solid #ddd}}.scroll{{overflow:auto}}li{{margin:8px 0}}</style></head><body><h1>全市场日线：突然拉涨/急跌，还是缓慢积累？</h1><p>2019-01-02至{str(audit['last_date'])[:10]}；本地{int(audit['securities'])}只沪深证券；描述性研究。</p><img src="data:image/png;base64,{image}" alt="市场涨跌集中度及示意"><h2>汇总结果</h2><div class="scroll">{main.to_html(index=False,border=0)}</div><h2>推荐指标及公式</h2>{defs.to_html(index=False,border=0)}<h2>口径</h2><ul>{''.join('<li>'+n+'</li>' for n in notes)}</ul><h2>核验</h2><p>{validation['independent_window_checks']}个随机窗口独立重算通过；逐日复权比例核对最大误差{audit['adjustment_log_error']:.3g}；所有输出通过非重叠、边界、日期和复利校验。</p><p>逐股最新指标：latest_metrics.csv；全量历史窗口：window_metrics.parquet；逐年与阈值敏感性：yearly.csv、threshold_sensitivity.csv。</p></body></html>'''
    (output/'report.html').write_text(html,encoding='utf-8')
    (output/'report.md').write_text('# 全市场日线涨跌路径研究\n\n'+main.to_markdown(index=False)+'\n\n'+defs.to_markdown(index=False)+'\n\n'+'\n'.join('- '+n for n in notes),encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output-dir',type=Path,default=DEFAULT_OUTPUT);args=parser.parse_args()
    out=args.output_dir
    if (out/'validation.json').exists(): raise RuntimeError('结果目录已完成，指定新目录以保留原研究')
    out.mkdir(parents=True,exist_ok=True)
    matrix,audit=prepare(out);windows,latest,summary=analyze(matrix,out)
    validation=validate(matrix,windows,latest,out,audit);render(out,windows,latest,summary,audit,validation)
    print(summary.to_string(index=False),flush=True);print('Completed:',out,flush=True)


if __name__=='__main__': main()
