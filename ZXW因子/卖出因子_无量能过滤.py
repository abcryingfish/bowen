"""股票实际日K轴上的无量能卖出信号。优先消费正式三个组件，无递推状态。"""
from pathlib import Path
from uuid import uuid4

import duckdb
import numpy as np
import pandas as pd
import polars as pl
from filelock import FileLock


FACTOR_ID = "sell_factor_no_volume_filter"
LABEL = "卖出因子（无量能过滤）"
COMPONENTS = ("mac_total", "top_escape_score", "j_overbought_factor")
KEYS = ["time", "htsc_code"]


def get_factor_catalog():
    return {"bundle_id": FACTOR_ID, "factor_name_map": {LABEL: FACTOR_ID}}


def get_factor_lookback_config():
    return {"bundle_id": FACTOR_ID, "bundle_lookback_days": 0, "factor_lookback_days": {FACTOR_ID: 0}}


def compute_signal(frame):
    # 三值 AND：任一有效分量非正即可确定为0，其余未知保留空值。
    parts = [pl.when(pl.col(k).is_finite()).then(pl.col(k) > 0) for k in COMPONENTS]
    return frame.select(*KEYS, pl.all_horizontal(*parts).cast(pl.Float32).alias("value"))


def _calculate_unregistered_stock(stock_root, segments_path, code, end):
    """单独计算无正式组件的新股，只消费截至目标日的真实K线与后复权分段。"""
    from 卖出因子_量能 import _build_mac_top_j_base_signal

    with duckdb.connect() as db:
        prices = db.execute("""
            SELECT time,open,high,low,close FROM read_parquet(?,union_by_name=true)
            WHERE htsc_code=? AND time<=? ORDER BY time
        """, [str(stock_root / "year=*/month=*/merged.parquet"), code, end]).df().set_index("time")
    events = (pl.scan_parquet(str(segments_path)).filter(pl.col("htsc_code") == code)
              .select("begin_date", "xdy").collect().to_pandas())
    events["begin_date"] = pd.to_datetime(events["begin_date"])
    events = events.loc[events["begin_date"] <= end].sort_values("begin_date").set_index("begin_date")
    ratios = events.xdy.astype(float)
    if ratios.index.has_duplicates or not np.isfinite(ratios).all() or (ratios <= 0).any():
        raise ValueError(f"{code} 复权分段异常")
    mult = ratios.cumprod().reindex(prices.index, method="ffill").fillna(1.)
    prices = prices.mul(mult, axis=0)
    if prices.index.has_duplicates or not np.isfinite(prices.to_numpy()).all() or (prices <= 0).any().any():
        raise ValueError(f"{code} 复权日K无效")
    o, h, l, c = [prices[[col]].rename(columns={col: code}) for col in ("open", "high", "low", "close")]
    result = _build_mac_top_j_base_signal(o, h, l, c, c.index, c.columns)
    return pl.from_pandas(result[code].rename("value").reset_index()).with_columns(
        pl.lit(code).alias("htsc_code"), pl.col("value").cast(pl.Float32)).select(*KEYS, "value")


def build_month(base, stock_root, segments_path, start, end, approved, target_codes=None, *, require_keys=True):
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    if start > end or start.to_period("M") != end.to_period("M"):
        raise ValueError("日期须在同一月份")
    suffix = Path(f"year={start.year}/month={start.month:02}/merged.parquet")
    dates = pl.col("time").is_between(start, end)
    axis = pl.scan_parquet(str(stock_root / suffix)).select(KEYS).cast({"time": pl.Datetime("us")}).filter(dates)
    if target_codes is not None:
        axis = axis.filter(pl.col("htsc_code").is_in(sorted(target_codes)))
    axis = axis.collect()
    if axis.is_duplicated().any() or axis.select(pl.any_horizontal(pl.all().is_null()).any()).item():
        raise ValueError(f"股票行情主键异常: {suffix}")
    registered = pl.col("htsc_code").is_in(sorted(approved))
    joined = axis.filter(registered)
    for key in COMPONENTS:
        src = (pl.scan_parquet(str(base / f"factor={key}" / suffix)).filter(dates & registered)
               .select(*KEYS, pl.col("value").alias(key), pl.lit(True).alias("_exists"))
               .cast({"time": pl.Datetime("us")}).collect())
        joined = joined.join(src, on=KEYS, how="left", validate="1:1")
        if require_keys and joined["_exists"].null_count():
            raise ValueError(f"{key} 缺少正式组件主键: {joined.filter(pl.col('_exists').is_null()).select(KEYS).head(3)}")
        joined = joined.drop("_exists")
    frames = [compute_signal(joined)]
    for code in axis.filter(~registered)["htsc_code"].unique().to_list():
        values = _calculate_unregistered_stock(stock_root, segments_path, code, end)
        frames.append(values.filter(dates).cast(frames[0].schema))
    return pl.concat(frames).sort(KEYS)


def append_partition(path, frame):
    if frame.is_empty():
        return 0
    if path.exists():
        old = pl.read_parquet(path).select(*KEYS, "value")
        frame = frame.join(old.select(KEYS), on=KEYS, how="anti")
        if frame.is_empty():
            return 0
        merged = pl.concat([old, frame.cast(old.schema)]).sort(KEYS)
    else:
        merged = frame
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid4().hex}.tmp")
    try:
        merged.write_parquet(tmp, compression="snappy")
        if not pl.read_parquet(tmp).equals(merged):
            raise IOError(f"新因子分区写入读回不一致: {path}")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return frame.height


def publish_range(base, stock_root, segments_path, start, end, approved, target_codes=None):
    base, stock_root = Path(base), Path(stock_root)
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    added = 0
    state = base / "_state"
    state.mkdir(parents=True, exist_ok=True)
    with FileLock(str(state / f"{FACTOR_ID}.lock")):
        for month in pd.period_range(start, end, freq="M"):
            lo, hi = max(start, month.start_time), min(end, month.end_time.normalize())
            frame = build_month(base, stock_root, segments_path, lo, hi, approved, target_codes)
            path = base / f"factor={FACTOR_ID}/year={lo.year}/month={lo.month:02}/merged.parquet"
            added += append_partition(path, frame)
    return added
