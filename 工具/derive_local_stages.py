"""复刻舆情面 board_sentiment.js 的 deriveLocalStages 算法。

前端算法：对收盘价序列做 ZigZag 转折点检测，阈值基于收益率标准差动态计算。
输出：每个转折点（波峰/波谷）的日期、方向、价格、区间收益等。
"""

from __future__ import annotations

import math
from pathlib import Path

import duckdb
import pandas as pd

STOCK_DAILY = r"D:\database\stock_basic_data_daily"
ADJ_FACTOR = r"D:\database\stock_adj_daily\adj_factor_daily"


def _load_close(htsc_code: str, con: duckdb.DuckDBPyConnection) -> pd.Series:
    """加载个股前复权收盘价序列。"""
    stock_glob = str(Path(STOCK_DAILY) / "year=*" / "month=*" / "merged.parquet").replace("\\", "/")
    adj_glob = str(Path(ADJ_FACTOR) / "year=*" / "month=*" / "merged.parquet").replace("\\", "/")

    sql = f"""
    WITH d AS (
        SELECT
            CAST(time AS DATE) AS trade_date,
            TRY_CAST(close AS DOUBLE) AS close
        FROM read_parquet('{stock_glob}', union_by_name=true, hive_partitioning=1)
        WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) = '{htsc_code}'
          AND close IS NOT NULL
    ),
    a AS (
        SELECT
            CAST(time AS DATE) AS trade_date,
            MAX(TRY_CAST(adj_factor AS DOUBLE)) AS adj_factor
        FROM read_parquet('{adj_glob}', union_by_name=true, hive_partitioning=1)
        WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) = '{htsc_code}'
        GROUP BY 1
    ),
    combined AS (
        SELECT
            d.trade_date,
            d.close * COALESCE(a.adj_factor, 1.0) AS close_adj
        FROM d
        ASOF LEFT JOIN a ON d.trade_date >= a.trade_date
        WHERE d.close IS NOT NULL
        ORDER BY d.trade_date
    )
    SELECT trade_date, close_adj FROM combined
    """
    df = con.execute(sql).df()
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.floor("D")
    df = df.dropna(subset=["trade_date", "close_adj"]).drop_duplicates("trade_date", keep="last")
    df = df.sort_values("trade_date").set_index("trade_date")
    return df["close_adj"]


def derive_boundaries(closes: list[float], threshold: float | None = None) -> list[int]:
    """复刻 JS deriveLocalStages 的 ZigZag 转折点检测。

    返回边界索引列表（0-based），每个边界是一个转折点。
    如果 threshold 为 None，从 closes 序列自动计算（基于日收益率标准差）。
    """
    n = len(closes)
    if n < 2:
        return []

    if threshold is None:
        # 日收益率
        changes = []
        for i in range(1, n):
            if closes[i - 1] and closes[i - 1] != 0:
                changes.append(closes[i] / closes[i - 1] - 1)
            else:
                changes.append(0.0)
        changes = [c for c in changes if math.isfinite(c)]
        if not changes:
            return []
        mean = sum(changes) / len(changes)
        variance = sum((c - mean) ** 2 for c in changes) / len(changes)
        raw_threshold = math.sqrt(variance) * math.sqrt(10) * 1.5
        threshold = min(0.15, max(0.06, raw_threshold))

    boundaries = [0]
    direction = 0  # 0=未定, 1=上涨中, -1=下跌中
    extreme_idx = 0
    anchor = closes[0]

    for idx in range(1, n):
        close = closes[idx]
        if not math.isfinite(close) or close == 0:
            continue

        if direction == 0:
            if anchor and anchor != 0:
                change = close / anchor - 1
            else:
                change = 0
            if change >= threshold:
                direction = 1
                extreme_idx = idx
            elif change <= -threshold:
                direction = -1
                extreme_idx = idx
            continue

        if direction > 0:
            if close >= closes[extreme_idx]:
                extreme_idx = idx
            elif closes[extreme_idx] != 0 and close / closes[extreme_idx] - 1 <= -threshold:
                if extreme_idx > boundaries[-1]:
                    boundaries.append(extreme_idx)
                direction = -1
                extreme_idx = idx
        else:  # direction < 0
            if close <= closes[extreme_idx]:
                extreme_idx = idx
            elif closes[extreme_idx] != 0 and close / closes[extreme_idx] - 1 >= threshold:
                if extreme_idx > boundaries[-1]:
                    boundaries.append(extreme_idx)
                direction = 1
                extreme_idx = idx

    if boundaries[-1] != n - 1:
        boundaries.append(n - 1)

    return boundaries


def classify_boundaries(
    boundaries: list[int], closes: list[float]
) -> list[dict]:
    """将边界分类为波峰/波谷，并生成区间信息。

    返回每个边界（除最后一个）的 stage 信息。
    波峰 = up 阶段的终点（上涨→下跌的转折）
    波谷 = down 阶段的终点（下跌→上涨的转折）
    """
    stages = []
    for i in range(len(boundaries) - 1):
        left = boundaries[i]
        right = boundaries[i + 1]
        first = closes[left]
        last = closes[right]
        ret = last / first - 1 if first and first != 0 else 0

        if ret >= 0.02:
            direction = "up"
            boundary_type = "peak"  # 上涨阶段终点 = 波峰
        elif ret <= -0.02:
            direction = "down"
            boundary_type = "valley"  # 下跌阶段终点 = 波谷
        else:
            direction = "range"
            # 震荡阶段：看前后
            if i > 0:
                prev_left = boundaries[i - 1]
                prev_first = closes[prev_left]
                prev_last = closes[left]
                prev_ret = prev_last / prev_first - 1 if prev_first else 0
                boundary_type = "peak" if prev_ret >= 0.02 else "valley" if prev_ret <= -0.02 else "range"
            else:
                boundary_type = "range"

        stages.append({
            "left_idx": left,
            "right_idx": right,
            "direction": direction,
            "boundary_type": boundary_type,
            "return_rate": ret,
            "trading_days": right - left + 1,
            "start_price": first,
            "end_price": last,
        })

    return stages


def run(htsc_code: str, *, window_days: int = 365) -> pd.DataFrame:
    """对一只股票运行 ZigZag 检测，返回波峰/波谷事件表。

    window_days: 模拟前端加载的日历天数（默认 365 天）。
    前端先加载 180 天，拖拽后扩展到 365 天，ZigZag 阈值基于当前可见窗口内的日收益率计算。
    这里用尾端 window_days 日历日的 bar 来计算阈值，用全历史序列做检测。
    """
    con = duckdb.connect()
    closes = _load_close(htsc_code, con)
    con.close()

    if len(closes) < 2:
        return pd.DataFrame()

    values = closes.values.tolist()
    dates = closes.index.tolist()

    # 取尾端 window_days 日历日的 bar 来算阈值（模拟前端可见窗口）
    end_date = dates[-1]
    window_start = end_date - pd.Timedelta(days=window_days)
    window_indices = [i for i, d in enumerate(dates) if d >= window_start]
    if len(window_indices) >= 2:
        window_values = [values[i] for i in window_indices]
        # 从窗口内计算阈值
        threshold = _compute_threshold(window_values)
    else:
        threshold = None  # 自动从全序列计算

    boundaries = derive_boundaries(values, threshold=threshold)
    stages = classify_boundaries(boundaries, values)

    rows = []
    for stage in stages:
        rows.append({
            "htsc_code": htsc_code,
            "stage_end_date": dates[stage["right_idx"]],
            "stage_start_date": dates[stage["left_idx"]],
            "boundary_type": stage["boundary_type"],
            "stage_direction": stage["direction"],
            "return_rate": stage["return_rate"],
            "trading_days": stage["trading_days"],
            "start_price": stage["start_price"],
            "end_price": stage["end_price"],
        })

    return pd.DataFrame(rows)


def _compute_threshold(closes: list[float]) -> float:
    """从日收益率序列计算 ZigZag 阈值。"""
    n = len(closes)
    changes = []
    for i in range(1, n):
        if closes[i - 1] and closes[i - 1] != 0:
            changes.append(closes[i] / closes[i - 1] - 1)
        else:
            changes.append(0.0)
    changes = [c for c in changes if math.isfinite(c)]
    if not changes:
        return 0.06
    mean = sum(changes) / len(changes)
    variance = sum((c - mean) ** 2 for c in changes) / len(changes)
    raw_threshold = math.sqrt(variance) * math.sqrt(10) * 1.5
    return min(0.15, max(0.06, raw_threshold))


if __name__ == "__main__":
    # 测试：002242.SZ
    code = "002242.SZ"
    print(f"=== {code} ZigZag 波峰/波谷 ===")
    df = run(code)
    if df.empty:
        print("无数据")
    else:
        # 只看 up/down 阶段（过滤 range）
        peaks = df[df["boundary_type"] == "peak"]
        valleys = df[df["boundary_type"] == "valley"]
        print(f"\n波峰 ({len(peaks)}):")
        for _, row in peaks.iterrows():
            print(f"  {row['stage_end_date'].strftime('%Y-%m-%d')}  "
                  f"区间={row['stage_start_date'].strftime('%Y-%m-%d')}→{row['stage_end_date'].strftime('%Y-%m-%d')}  "
                  f"收益={row['return_rate']:.2%}  days={row['trading_days']}")
        print(f"\n波谷 ({len(valleys)}):")
        for _, row in valleys.iterrows():
            print(f"  {row['stage_end_date'].strftime('%Y-%m-%d')}  "
                  f"区间={row['stage_start_date'].strftime('%Y-%m-%d')}→{row['stage_end_date'].strftime('%Y-%m-%d')}  "
                  f"收益={row['return_rate']:.2%}  days={row['trading_days']}")

        # 对照用户给的日期
        user_dates = {
            "2024-09-13": "valley",
            "2024-10-08": "peak",
            "2024-11-01": "valley",
            "2024-12-12": "peak",
            "2025-01-13": "valley",
            "2025-03-19": "peak",
            "2025-04-07": "valley",
        }
        print("\n=== 对照用户给的日期 ===")
        for d, expected in user_dates.items():
            match = df[df["stage_end_date"] == pd.Timestamp(d)]
            if not match.empty:
                actual = match.iloc[0]["boundary_type"]
                ok = "✓" if actual == expected else "✗"
                print(f"  {d}  期望={expected}  实际={actual}  {ok}")
            else:
                print(f"  {d}  期望={expected}  未找到 ✗")