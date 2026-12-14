"""同花顺二级行业走弱、个股显著独立上涨的卖出信号参数对照。"""
import json
from pathlib import Path

import duckdb
import numpy as np
from numba import njit
import pandas as pd
from filelock import FileLock


BUNDLE_ID = "stock_industry_independent_rise"
MEMBERS = Path(__file__).resolve().parents[1] / "可视化/股票池/ths_industries.json"
EXTREME_WINDOW = 504
STOCK_RETURN_FLOOR = 0.08
INDUSTRY_RETURN_CAP = 0.01

VARIANTS = {
    "sell_stock_independent_20d_p70_2of4_3d_up": {
        "label": "放宽要求之2-个股历史要求放宽-近日涨幅限制",
        "window": 20,
        "quantile": 0.60,
        "positive_blocks": 2,
        "stock_return_quantile": 0.70,
        "recent_stock_return_days": 3,
    },
    "sell_stock_independent_20d_p60_2of4": {
        "label": "放宽要求之卖出信号（个股行业独立上涨·20日P60·2/4）",
        "window": 20,
        "quantile": 0.60,
        "positive_blocks": 2,
    },
    "sell_stock_independent_20d_p90_3of4": {
        "label": "卖出信号（个股行业独立上涨·20日P90·3/4）",
        "window": 20,
        "quantile": 0.90,
        "positive_blocks": 3,
    },
    "sell_stock_independent_40d_p90_3of4": {
        "label": "卖出信号（个股行业独立上涨·40日P90·3/4）",
        "window": 40,
        "quantile": 0.90,
        "positive_blocks": 3,
    },
    "sell_stock_independent_40d_p95_3of4": {
        "label": "卖出信号（个股行业独立上涨·40日P95·3/4）",
        "window": 40,
        "quantile": 0.95,
        "positive_blocks": 3,
    },
    "sell_stock_independent_40d_p90_4of4": {
        "label": "卖出信号（个股行业独立上涨·40日P90·4/4）",
        "window": 40,
        "quantile": 0.90,
        "positive_blocks": 4,
    },
}
LABEL_TO_ID = {item["label"]: factor_id for factor_id, item in VARIANTS.items()}
FACTOR_IDS = tuple(VARIANTS)


def get_factor_catalog():
    return {"bundle_id": BUNDLE_ID, "factor_name_map": LABEL_TO_ID.copy()}


def get_factor_lookback_config():
    days = EXTREME_WINDOW + max(item["window"] for item in VARIANTS.values())
    return {"bundle_id": BUNDLE_ID, "bundle_lookback_days": days,
            "factor_lookback_days": {key: days for key in FACTOR_IDS}}


@njit(cache=True)
def _scores(stock, sector, first, window, history):
    """每个窗口共用回归系数、历史残差分布和分段计算。reason 见 REASONS。"""
    size = len(stock)
    percentile = np.zeros(size)
    blocks = np.zeros(size, np.int8)
    stock10_p90 = np.zeros(size, np.bool_)
    stock10_p70 = np.zeros(size, np.bool_)
    industry10_pass = np.zeros(size, np.bool_)
    recent3_positive = np.zeros(size, np.bool_)
    opposite_day = np.zeros(size, np.bool_)
    reason = np.full(size, 2, np.int8)
    # 价格的前缀差用于区间收益，缺失计数防止跳过损坏的中间端点。
    bad = np.zeros(size + 1, np.int64)
    for i in range(size):
        bad[i + 1] = bad[i] + int(not (np.isfinite(stock[i]) and np.isfinite(sector[i])))
    for t in range(max(first, history + window), size):
        anchor = t - window
        begin = anchor - history
        if bad[t + 1] != bad[begin]:
            reason[t] = 3
            continue
        y = np.diff(stock[begin:anchor + 1])
        x = np.diff(sector[begin:anchor + 1])
        xc = x - x.mean()
        var = np.dot(xc, xc)
        if var <= 0:
            reason[t] = 4
            continue
        reason[t] = 0
        s10 = stock[t] - stock[t-10]
        b10 = sector[t] - sector[t-10]
        # 短期涨幅门槛严格取短期窗口开始前504组收益（共495个10日窗口）。
        sb = t-10-history
        s_hist = stock[sb+10:t-9] - stock[sb:t-19]
        b_hist = sector[sb+10:t-9] - sector[sb:t-19]
        stock10_p90[t] = s10 >= max(np.log1p(STOCK_RETURN_FLOOR), np.quantile(s_hist, .90))
        stock10_p70[t] = s10 >= max(np.log1p(STOCK_RETURN_FLOOR), np.quantile(s_hist, .70))
        industry10_pass[t] = (b10 <= np.log1p(INDUSTRY_RETURN_CAP)
                              and b10 <= np.quantile(np.abs(b_hist), .25))
        recent3_positive[t] = stock[t] - stock[t-3] > 0
        opposite_day[t] = stock[t] < stock[t-1] and sector[t] > sector[t-1]
        beta = np.dot(xc, y-y.mean()) / var
        alpha = y.mean() - beta*x.mean()
        current = stock[t]-stock[anchor]-beta*(sector[t]-sector[anchor])
        if current-window*alpha <= 0:
            continue
        step = window // 4
        for k in range(4):
            left = anchor + k*step
            right = left + step
            if stock[right]-stock[left]-beta*(sector[right]-sector[left])-step*alpha > 0:
                blocks[t] += 1
        # 同一系数下，比较等长残差时 alpha 项抵消。历史窗口全部在 anchor 及以前。
        past = (stock[begin+window:anchor+1] - stock[begin:anchor-window+1]
                - beta*(sector[begin+window:anchor+1] - sector[begin:anchor-window+1]))
        percentile[t] = np.mean(past <= current)
    return (percentile, blocks, reason, stock10_p90, stock10_p70,
            industry10_pass, recent3_positive, opposite_day)


REASONS = {1: "无最新行业归属", 2: "两年回归及观察期预热不足",
           3: "窗口内个股或行业价格缺失或无效", 4: "行业回归方差为零"}


def calculate(root, members, start, end, codes, variants):
    """按逐股真实日K取足上下文，只返回目标区间，对应行业取相同日期端点。"""
    keys = list(variants)
    windows = sorted({variants[key]["window"] for key in keys})
    if not windows or any(w < 10 or w % 4 for w in windows):
        raise ValueError("趋势窗口至少10期并须能四等分")
    if any(not 0 < item["quantile"] <= 1 or not 1 <= item["positive_blocks"] <= 4
           for item in variants.values()):
        raise ValueError("残差分位或分段参数无效")
    rows = [(c, g["index"]) for g in members["industries"] for c, _ in g["stocks"]]
    mapping = pd.DataFrame(rows, columns=["htsc_code", "industry"]).drop_duplicates()
    if mapping.htsc_code.duplicated().any():
        raise ValueError("同花顺二级行业存在一股多行业")
    glob = "year=*/month=*/merged.parquet"
    if codes is None:
        stock_files = str(root / "stock_basic_data_daily" / glob)
        with duckdb.connect() as db:
            codes = db.execute("""SELECT DISTINCT htsc_code FROM read_parquet(?,union_by_name=true)
                WHERE time<=? AND regexp_full_match(htsc_code,'[0-9]{6}\\.(SH|SZ|BJ)')
                ORDER BY htsc_code""", [stock_files, end]).df()["htsc_code"].tolist()
    approved = pd.DataFrame({"htsc_code": pd.Series(sorted(set(codes)), dtype="string")})
    with duckdb.connect() as db:
        db.execute("SET threads=4")
        segfile = str(root / "stock_adj_daily/adj_factor_segments.parquet")
        db.execute("""CREATE TEMP TABLE seg AS SELECT s.htsc_code,begin_date,xdy
            FROM read_parquet(?) s JOIN approved USING(htsc_code) WHERE begin_date<=?""",[segfile, end])
        if db.sql("""SELECT count(*) FROM (SELECT htsc_code,begin_date FROM seg GROUP BY ALL
             HAVING count(*)>1 OR count(xdy)<count(*) OR min(xdy)<=0 OR NOT bool_and(isfinite(xdy)))""").fetchone()[0]:
            raise ValueError("后复权分段重复或倍率无效")
        prices = db.execute("""WITH input AS (
            SELECT time,htsc_code,close FROM read_parquet(?) JOIN approved USING(htsc_code)
            WHERE time<=? AND NOT (htsc_code='002062.SZ' AND time BETWEEN '2021-05-24' AND '2021-05-25')
        ), active AS (SELECT DISTINCT htsc_code FROM input WHERE time>=?),
        history AS (
            SELECT * FROM input JOIN active USING(htsc_code) WHERE time<?
            QUALIFY row_number() OVER (PARTITION BY htsc_code ORDER BY time DESC)<=?
        ), bars AS (SELECT * FROM history UNION ALL SELECT * FROM input WHERE time>=?),
        adj AS (SELECT htsc_code,begin_date,product(xdy) OVER (
            PARTITION BY htsc_code ORDER BY begin_date) AS mult FROM seg),
        sector_prices AS (SELECT time,htsc_code AS industry,close FROM read_parquet(?) WHERE time<=?)
        SELECT p.time,p.htsc_code,m.industry,p.close*coalesce(a.mult,1) AS stock,i.close AS sector
        FROM bars p LEFT JOIN mapping m USING(htsc_code)
        LEFT JOIN sector_prices i ON i.time=p.time AND i.industry=m.industry
        ASOF LEFT JOIN adj a ON a.htsc_code=p.htsc_code AND p.time>=a.begin_date
        ORDER BY p.htsc_code,p.time""", [str(root/"stock_basic_data_daily"/glob), end, start, start,
            EXTREME_WINDOW+max(windows),start,str(root/"index_data_daily"/glob),end]).df()
    if prices.duplicated(["time","htsc_code"]).any():
        raise ValueError("个股/行业行情产生重复股票日期")
    prices["htsc_code"] = prices["htsc_code"].astype("category")
    prices["industry"] = prices["industry"].astype("category")
    results = []
    for _, frame in prices.groupby("htsc_code", observed=True, sort=False):
        first = frame.time.searchsorted(pd.Timestamp(start))
        out = frame.iloc[first:][["time","htsc_code","industry"]].copy()
        mapped = frame.industry.notna().all()
        with np.errstate(divide="ignore",invalid="ignore"):
            stock = np.log(frame.stock.to_numpy(dtype=float))
            sector = np.log(frame.sector.to_numpy(dtype=float))
        for window in windows:
            if mapped:
                (rank, blocks, why, stock10_p90, stock10_p70,
                 industry10_pass, recent3_positive, opposite_day) = _scores(
                    stock, sector, first, window, EXTREME_WINDOW
                )
                why = why[first:]
            else:
                why = np.ones(len(out),dtype=np.int8)
            out[f"reason_{window}"] = why
            for key in keys:
                v = variants[key]
                if v["window"] == window:
                    if not mapped:
                        hit = np.zeros(len(out), dtype=bool)
                    else:
                        stock_filter = stock10_p70 if v.get("stock_return_quantile", 0.90) == 0.70 else stock10_p90
                        hit = ((rank[first:] >= v["quantile"])
                               & (blocks[first:] >= v["positive_blocks"])
                               & stock_filter[first:]
                               & industry10_pass[first:]
                               & ~opposite_day[first:])
                        recent_days = v.get("recent_stock_return_days", 0)
                        if recent_days == 3:
                            hit &= recent3_positive[first:]
                    out[key] = np.where(why == 0, hit, np.nan).astype("float32")
        results.append(out)
    if not results:
        return pd.DataFrame(columns=["time","htsc_code","industry",*keys])
    return pd.concat(results, ignore_index=True)


def publish_range(root, base, ranges, codes=None, report=None, members=MEMBERS):
    """各字段按自身写入计划追加；重复运行保留已有主键和空值。"""
    if not ranges or not len(codes):
        return {}
    selected = {key: VARIANTS[key] for key in ranges}
    snapshot = json.loads(Path(members).read_text(encoding="utf-8"))
    start = min(pair[0] for pair in ranges.values())
    end = max(pair[1] for pair in ranges.values())
    frame = calculate(Path(root), snapshot, start, end, codes, selected)
    if frame.empty:
        return {}
    base = Path(base)
    state = base / "_state"
    state.mkdir(parents=True,exist_ok=True)
    counts = {}
    with FileLock(str(state / f"{BUNDLE_ID}.lock")):
        for key,(lo,hi) in ranges.items():
            subset = frame.loc[frame.time.between(lo,hi),["time","htsc_code",key]].rename(columns={key:"value"})
            counts[key] = 0
            for month, part in subset.groupby(subset.time.dt.to_period("M")):
                path = base / f"factor={key}/year={month.year}/month={month.month:02}/merged.parquet"
                path.parent.mkdir(parents=True,exist_ok=True)
                part = part.assign(htsc_code=part.htsc_code.astype(str))
                if path.exists():
                    old = pd.read_parquet(path)
                    existing = old.set_index(["time","htsc_code"]).index
                    part = part.loc[~part.set_index(["time","htsc_code"]).index.isin(existing)]
                    if part.empty:
                        continue
                else:
                    old = None
                counts[key] += len(part)
                merged = pd.concat([old,part],ignore_index=True) if old is not None else part
                tmp = path.with_suffix(".parquet.tmp")
                merged.sort_values(["time","htsc_code"]).to_parquet(tmp,index=False)
                tmp.replace(path)
    if report:
        report = Path(report)
        report.mkdir(parents=True,exist_ok=True)
        reasons = [f"reason_{w}" for w in sorted({v["window"] for v in selected.values()})]
        missing = frame.loc[frame[reasons].ne(0).any(axis=1),["htsc_code","time","industry",*reasons]]
        missing.to_parquet(report/"未知位置.parquet",index=False)
        coverage = frame.groupby("time")[list(selected)].count()
        coverage["应有股票数"] = frame.groupby("time").size()
        coverage.to_parquet(report/"逐日有效覆盖.parquet")
        summary = {"snapshot":snapshot["asOf"],"reason_codes":REASONS,"variants":selected,
                   "rows":len(frame),"stocks":frame.htsc_code.nunique(),"first":str(frame.time.min().date()),
                   "last":str(frame.time.max().date()),"signals":{}, "valid":{}}
        for key in selected:
            summary["signals"][key] = int(frame[key].eq(1).sum())
            summary["valid"][key] = int(frame[key].count())
        (report/"验收.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    return counts
