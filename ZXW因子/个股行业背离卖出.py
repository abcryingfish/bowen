"""按15期涨跌和60期回归β/α识别个股相对同花顺二级行业的走势背离。"""
import argparse
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
from filelock import FileLock


FACTOR_ID = "sell_stock_industry_divergence_15d"
LABEL = "卖出信号（个股与二级行业15日背离）"
MEMBERS = Path(__file__).resolve().parents[1] / "可视化/股票池/ths_industries.json"
BUNDLE_ID = "stock_industry_divergence"


def get_factor_catalog():
    return {"bundle_id": BUNDLE_ID, "factor_name_map": {LABEL: FACTOR_ID}}


def get_factor_lookback_config():
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": 100,
        "factor_lookback_days": {FACTOR_ID: 100},
    }


def calculate(db, root, snapshot, end, start=None, target_codes=None):
    root = Path(root)
    end = pd.Timestamp(end).floor("D")
    computation_start = None
    if start is not None:
        start = pd.Timestamp(start).floor("D")
        stock_files = str(root / "stock_basic_data_daily" / "year=*/month=*/merged.parquet")
        computation_start = db.execute(
            """SELECT min(time) FROM (
                SELECT DISTINCT time FROM read_parquet(?,union_by_name=true)
                WHERE time<? ORDER BY time DESC LIMIT 61
            )""",
            [stock_files, start],
        ).fetchone()[0]
    rows = [(code, g["index"]) for g in snapshot["industries"] for code, _ in g["stocks"]]
    members = pd.DataFrame(rows, columns=["code", "industry"]).drop_duplicates()
    if members.code.duplicated().any():
        raise ValueError("同花顺二级行业存在一股多行业")
    db.register("members", members)
    glob = "year=*/month=*/merged.parquet"
    segments = str(root / "stock_adj_daily/adj_factor_segments.parquet")
    stock_files = str(root / "stock_basic_data_daily" / glob)
    prices = db.read_parquet(stock_files, union_by_name=True).project("time,htsc_code,close")
    adjustments = db.read_parquet(segments)
    if target_codes is not None:
        codes = pd.DataFrame({"htsc_code": pd.Series(sorted({str(code).strip().upper() for code in target_codes if str(code).strip()}), dtype="string")})
        allowed = db.from_df(codes)
        prices = prices.join(allowed, "htsc_code", how="semi")
        adjustments = adjustments.join(allowed, "htsc_code", how="semi")
    prices.create_view("input_stock_prices")
    adjustments.create_view("input_adjustments")
    stock_source = "input_stock_prices"
    index_start = computation_start
    bar_args = [end, end]
    if computation_start is not None:
        db.execute("""CREATE TEMP TABLE recent_stock AS
            SELECT time,htsc_code,close FROM input_stock_prices
            WHERE time BETWEEN ? AND ?""", [computation_start, end])
        db.execute("""CREATE TEMP TABLE older_stock AS
            WITH target_codes AS (
                SELECT DISTINCT htsc_code FROM recent_stock WHERE time BETWEEN ? AND ?
            ), shortages AS (
                SELECT t.htsc_code,61-count(r.time) AS missing_bars
                FROM target_codes t LEFT JOIN recent_stock r
                    ON r.htsc_code=t.htsc_code AND r.time<?
                GROUP BY t.htsc_code HAVING 61-count(r.time)>0
            ), ranked AS (
                SELECT p.time,p.htsc_code,p.close,s.missing_bars,
                    row_number() OVER (PARTITION BY p.htsc_code ORDER BY p.time DESC) AS rank
                FROM input_stock_prices p
                JOIN shortages s ON s.htsc_code=p.htsc_code
                WHERE p.time<?
            )
            SELECT time,htsc_code,close FROM ranked WHERE rank<=missing_bars""",
            [start, end, start, computation_start])
        stock_source = "(SELECT * FROM recent_stock UNION ALL SELECT * FROM older_stock)"
        earliest_stock = db.execute("SELECT min(time) FROM older_stock").fetchone()[0]
        if earliest_stock is not None:
            index_start = min(index_start, earliest_stock)
    invalid = db.execute("""SELECT count(*) FROM (SELECT htsc_code,begin_date FROM input_adjustments
        WHERE begin_date<=? GROUP BY ALL HAVING count(*)>1 OR count(xdy)<>count(*)
        OR min(xdy)<=0 OR NOT bool_and(isfinite(xdy)))""", [end]).fetchone()[0]
    if invalid:
        raise ValueError("股票后复权分段重复或倍率无效")
    db.execute("""CREATE TEMP TABLE bars AS
        WITH adj AS (SELECT htsc_code,begin_date,product(xdy) OVER
            (PARTITION BY htsc_code ORDER BY begin_date) AS mult FROM input_adjustments WHERE begin_date<=?)
        SELECT p.time,p.htsc_code,p.close*coalesce(a.mult,1) AS price FROM
        (SELECT time,htsc_code,close FROM """ + stock_source + """ WHERE time<=?) p
        ASOF LEFT JOIN adj a ON p.htsc_code=a.htsc_code AND p.time>=a.begin_date""",
        bar_args)
    index_files = str(root / "index_data_daily" / glob)
    lower_bound = " AND time>=?" if computation_start is not None else ""
    db.execute("""CREATE TEMP TABLE ix AS SELECT time,htsc_code AS industry,close AS price
        FROM read_parquet(?,union_by_name=true) WHERE time<=?""" + lower_bound
        + " AND htsc_code IN (SELECT industry FROM members)",
        [index_files, end] + ([index_start] if computation_start is not None else []))
    db.execute("""CREATE TEMP TABLE daily_returns AS
        WITH stock_series AS (
            SELECT b.time,b.htsc_code,m.industry,b.price,
                lag(b.time) OVER (PARTITION BY b.htsc_code ORDER BY b.time) AS prev_time,
                lag(b.price) OVER (PARTITION BY b.htsc_code ORDER BY b.time) AS prev_price
            FROM bars b LEFT JOIN members m ON m.code=b.htsc_code
        )
        SELECT s.time,s.htsc_code,s.industry,s.price,s.prev_time,s.prev_price,
            i0.price AS paired_prev_industry_price,
            CASE WHEN s.price>0 AND s.prev_price>0 AND i.price>0 AND i0.price>0
                THEN ln(s.price/s.prev_price) END AS stock_log_return,
            CASE WHEN s.price>0 AND s.prev_price>0 AND i.price>0 AND i0.price>0
                THEN ln(i.price/i0.price) END AS industry_log_return
        FROM stock_series s
        LEFT JOIN ix i ON i.time=s.time AND i.industry=s.industry
        LEFT JOIN ix i0 ON i0.time=s.prev_time AND i0.industry=s.industry""")
    db.execute("""CREATE TEMP TABLE beta_history AS
        SELECT *,count(stock_log_return) OVER w AS paired_returns,
            covar_pop(stock_log_return,industry_log_return) OVER w AS covariance,
            var_pop(industry_log_return) OVER w AS industry_variance,
            avg(stock_log_return) OVER w AS mean_stock_return,
            avg(industry_log_return) OVER w AS mean_industry_return
        FROM daily_returns
        WINDOW w AS (PARTITION BY htsc_code ORDER BY time
            ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING)""")
    # 停牌或限定股票池时，15期端点仍使用市场交易日历。
    db.execute("""CREATE TEMP TABLE market_dates AS
        SELECT DISTINCT time FROM read_parquet(?,union_by_name=true)
        WHERE time BETWEEN (SELECT min(time) FROM bars) AND ?""", [stock_files, end])
    db.execute("""CREATE TEMP TABLE result AS
        WITH cal AS (
            SELECT time,lag(time,15) OVER (ORDER BY time) AS prev15
            FROM market_dates
        ),
        prices AS (
            SELECT b.time,b.htsc_code,b.industry,c.prev15,b.price AS stock_price,
                p.price AS stock_price15,i.price AS industry_price,i0.price AS industry_price15,
                b.prev_price AS prev_stock_price,b.paired_prev_industry_price,
                b.paired_returns,b.covariance,b.industry_variance,
                b.mean_stock_return,b.mean_industry_return
            FROM beta_history b JOIN cal c ON c.time=b.time
            LEFT JOIN bars p ON p.time=c.prev15 AND p.htsc_code=b.htsc_code
            LEFT JOIN ix i ON i.time=b.time AND i.industry=b.industry
            LEFT JOIN ix i0 ON i0.time=c.prev15 AND i0.industry=b.industry
        ),
        estimates AS (
            SELECT *,
                CASE WHEN paired_returns>=40 AND industry_variance>0
                    THEN covariance/industry_variance END AS beta,
                CASE WHEN paired_returns>=40 AND industry_variance>0
                    THEN mean_stock_return-(covariance/industry_variance)*mean_industry_return
                END AS alpha_daily,
                CASE WHEN stock_price>0 AND stock_price15>0
                    THEN ln(stock_price/stock_price15) END AS stock_log_return15,
                CASE WHEN industry_price>0 AND industry_price15>0
                    THEN ln(industry_price/industry_price15) END AS industry_log_return15
            FROM prices
        ),
        inputs AS (
            SELECT *,CASE
                WHEN industry IS NULL THEN '无最新行业归属'
                WHEN prev15 IS NULL THEN '市场历史不足15期'
                WHEN stock_price15 IS NULL THEN '个股15期前无收盘价'
                WHEN industry_price15 IS NULL OR industry_price IS NULL THEN '行业区间端点缺行情'
                WHEN least(stock_price,stock_price15,industry_price,industry_price15)<=0
                    OR NOT coalesce(isfinite(stock_price) AND isfinite(stock_price15)
                        AND isfinite(industry_price) AND isfinite(industry_price15),false)
                    THEN '收盘价无效'
                WHEN paired_returns<40 OR industry_variance IS NULL OR industry_variance<=0
                    THEN '60期行业回归有效样本不足'
                WHEN NOT coalesce(isfinite(beta) AND isfinite(alpha_daily),false)
                    THEN '行业回归估计无效'
            END AS reason
            FROM estimates
        ), directions AS (
            SELECT *,
                CASE WHEN prev_stock_price>0 AND isfinite(prev_stock_price)
                    THEN sign(stock_price-prev_stock_price) END AS stock_day,
                CASE WHEN paired_prev_industry_price>0 AND isfinite(paired_prev_industry_price)
                    THEN sign(industry_price-paired_prev_industry_price) END AS industry_day
            FROM inputs
        ), signals AS (
            SELECT *,stock_log_return15>0 AND beta>0 AND beta<=1.00
                AND abs(exp(15*alpha_daily)-1)>=0.007
                AND NOT (stock_day<0 AND industry_day>0)
                AND (industry_log_return15<=0 OR (stock_day>0 AND industry_day<=0))
                AS hit
            FROM directions
        )
        SELECT time,htsc_code,industry,stock_log_return15,industry_log_return15,beta,alpha_daily,
            stock_day,industry_day,
            CASE WHEN reason IS NULL THEN hit::FLOAT END AS value,
            CASE WHEN reason IS NULL AND hit IS NULL THEN '单日方向缺少有效前收盘价'
                ELSE reason END AS reason FROM signals""")
    n, unique = db.sql("SELECT count(*),count(DISTINCT (time,htsc_code)) FROM result").fetchone()
    if n != unique or n != db.sql("SELECT count(*) FROM bars").fetchone()[0]:
        raise ValueError("输出主键与真实股票日K不一致")


def generate(root, members, end, stage, report):
    dest = stage / f"factor={FACTOR_ID}"
    dest.mkdir(parents=True,exist_ok=False)
    report.mkdir(parents=True,exist_ok=True)
    snapshot = json.loads(members.read_text(encoding="utf-8"))
    with duckdb.connect() as db:
        db.execute("SET threads=4")
        calculate(db, root, snapshot, end)
        for (month,) in db.sql("SELECT DISTINCT date_trunc('month',time) FROM result ORDER BY 1").fetchall():
            path = dest/f"year={month.year}/month={month.month:02}/merged.parquet"
            path.parent.mkdir(parents=True,exist_ok=True)
            db.execute(f"""COPY (SELECT time,htsc_code,value FROM result WHERE time>=? AND
                time < ? + INTERVAL '1 month' ORDER BY time,htsc_code) TO '{path.as_posix()}'
                (FORMAT PARQUET,COMPRESSION SNAPPY)""",[month,month])
        diff = db.execute("""SELECT count(*) FROM result r FULL JOIN read_parquet(?) f USING(time,htsc_code)
            WHERE r.time IS NULL OR f.time IS NULL OR r.value IS DISTINCT FROM f.value""",
            [str(dest/"year=*/month=*/merged.parquet")]).fetchone()[0]
        if diff:
            raise ValueError(f"读回差异 {diff}")
        gaps = report/"未知位置.parquet"
        db.execute(f"""COPY (SELECT time,htsc_code,industry,reason FROM result WHERE reason IS NOT NULL
            ORDER BY time,htsc_code) TO '{gaps.as_posix()}' (FORMAT PARQUET,COMPRESSION ZSTD)""")
        summary = db.sql("""SELECT min(time)::DATE AS first_day,max(time)::DATE AS latest,
            count(*) AS rows,count(DISTINCT htsc_code) AS stocks,count(value) AS valid,
            count_if(value=1) AS hits,count_if(value IS NULL) AS unknown FROM result""").df().iloc[0].to_dict()
        summary["unknown_reasons"] = dict(db.sql("""SELECT reason,count(*) FROM result
            WHERE reason IS NOT NULL GROUP BY reason""").fetchall())
        summary["snapshot"] = snapshot["asOf"]
        bad_hits = db.sql("""SELECT count(*) FROM result WHERE value=1 AND stock_day<0
            AND industry_day>0""").fetchone()[0]
        if bad_hits:
            raise ValueError(f"股跌行业涨误触发 {bad_hits} 行")
        summary["stock_down_industry_up_hits"] = bad_hits
        summary["parameters"] = {
            "return_window_market_sessions": 15,
            "beta_window_prior_stock_observations": 60,
            "beta_min_paired_returns": 40,
            "beta_range": "(0, 1.00]",
            "alpha_definition": "60期回归截距，按15期等效收益转换",
            "alpha_15d_abs_min": 0.007,
            "trigger": "个股15期上涨，行业15期不涨或当日股涨行业不涨；当日股跌行业涨排除",
            "resume_direction": "复牌时使用当前个股日K与上一根真实个股日K的配对区间，同步计算行业方向",
        }
        (report/"验收.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2,default=str),encoding="utf8")
        print(summary,flush=True)


def _append_frame(path, frame):
    if frame.empty:
        return 0
    if path.exists():
        old = pd.read_parquet(path, columns=["time", "htsc_code", "value"])
        frame = pd.concat([old, frame], ignore_index=True).drop_duplicates(
            ["time", "htsc_code"], keep="first"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{pd.Timestamp.now().value}.tmp")
    frame.sort_values(["time", "htsc_code"]).to_parquet(tmp, index=False)
    tmp.replace(path)
    return len(frame)


def publish_range(root, members, start, end, base, target_codes=None):
    """盘后追加计划区间，整段因子结果只在进程内计算，正式文件只追加目标日期。"""
    root, base = Path(root), Path(base)
    start, end = pd.Timestamp(start).floor("D"), pd.Timestamp(end).floor("D")
    if start > end:
        return 0
    snapshot = json.loads(Path(members).read_text(encoding="utf-8"))
    with duckdb.connect() as db:
        db.execute("SET threads=4")
        calculate(db, root, snapshot, end, start=start, target_codes=target_codes)
        frame = db.execute(
            "SELECT time,htsc_code,value FROM result WHERE time BETWEEN ? AND ?",
            [start, end],
        ).df()
    added = 0
    with FileLock(str(base / "_state" / f"{FACTOR_ID}.lock")):
        for month, part in frame.groupby(pd.to_datetime(frame["time"]).dt.to_period("M")):
            path = base / f"factor={FACTOR_ID}/year={month.year}/month={month.month:02}/merged.parquet"
            added += _append_frame(path, part)
    return added


if __name__=="__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=Path("D:/database"))
    parser.add_argument("--members",type=Path,default=MEMBERS)
    parser.add_argument("--end",type=pd.Timestamp,required=True)
    parser.add_argument("--stage",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    generate(args.root,args.members,args.end,args.stage,args.report)
