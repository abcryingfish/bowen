from __future__ import annotations

from itertools import groupby
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

QMT_COMPANY_ROOT = Path(r"D:\database\qmt_company_data")
QMT_FUNDAMENTAL_VALUATION_DIR = QMT_COMPANY_ROOT / "table=factor_fundamental_valuation"
QMT_INCOME_DIR = QMT_COMPANY_ROOT / "table=Income"
QMT_PERSHARE_INDEX_DIR = QMT_COMPANY_ROOT / "table=PershareIndex"

PE_THRESHOLD = 50.0
PE_MIN_THRESHOLD = 0.0
PB_THRESHOLD = 6.0
ROE_THRESHOLD = 10.0
OPER_REVENUE_YOY_THRESHOLD = 10.0

BUY_COL = "strong_buy_signal"


def _merged_glob(base: Path) -> str:
    return (base / "year=*" / "month=*" / "merged.parquet").as_posix()


def _empty_valuation_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=["htsc_code", "time", "pe", "pettm", "pb"])


def _empty_indicator_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "htsc_code",
            "end_date",
            "announce_date",
            "indicator_asof_date",
            "roe",
            "roe_5y_avg",
            "weighted_roe",
            "cut_roe",
            "oper_revenue_yoy",
        ]
    )


def _qmt_fundamental_frame_columns() -> list[str]:
    return [
        "htsc_code",
        "time",
        "income_report_date",
        "income_announce_date",
        "pe_ttm",
        "pb",
        "roe",
        "net_roe",
        "revenue",
    ]


def _normalize_loaded_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = df.copy()
    for column in columns:
        if column not in out.columns:
            out[column] = pd.NA
    return out[columns]


def _read_q4_income_frame(
    con: duckdb.DuckDBPyConnection,
    path: str,
    placeholders: str,
    params: list[str],
) -> pd.DataFrame:
    return con.execute(
        f"""
        SELECT
            UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
            CAST(report_date AS TIMESTAMP) AS end_date,
            CAST(announce_date AS TIMESTAMP) AS announce_date,
            TRY_CAST(revenue AS DOUBLE) AS revenue
        FROM read_parquet(?, hive_partitioning=1, union_by_name=true)
        WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) IN ({placeholders})
          AND strftime(CAST(report_date AS DATE), '%m-%d') = '12-31'
        """,
        [path, *params],
    ).fetchdf()


def _read_q4_roe_frame(
    con: duckdb.DuckDBPyConnection,
    path: str,
    placeholders: str,
    params: list[str],
) -> pd.DataFrame:
    return con.execute(
        f"""
        SELECT
            UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
            CAST(report_date AS TIMESTAMP) AS end_date,
            CAST(announce_date AS TIMESTAMP) AS announce_date,
            TRY_CAST(equity_roe AS DOUBLE) AS equity_roe,
            TRY_CAST(net_roe AS DOUBLE) AS net_roe,
            TRY_CAST(du_return_on_equity AS DOUBLE) AS du_return_on_equity
        FROM read_parquet(?, hive_partitioning=1, union_by_name=true)
        WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) IN ({placeholders})
          AND strftime(CAST(report_date AS DATE), '%m-%d') = '12-31'
        """,
        [path, *params],
    ).fetchdf()


def _normalize_q4_versions(frame: pd.DataFrame, value_columns: list[str]) -> pd.DataFrame:
    """Keep report versions; same-day duplicates retain the last source record."""
    columns = ["htsc_code", "end_date", "announce_date", *value_columns]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    out = frame.reindex(columns=columns).copy()
    out = out.dropna(subset=["htsc_code", "end_date", "announce_date"])
    out["htsc_code"] = out["htsc_code"].astype(str).str.strip().str.upper()
    for column in ("end_date", "announce_date"):
        out[column] = pd.to_datetime(out[column], errors="coerce").dt.normalize()
    for column in value_columns:
        out[column] = pd.to_numeric(out[column], errors="coerce").replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=["end_date", "announce_date"])
    out = out[out["htsc_code"].ne("") & out["end_date"].dt.strftime("%m-%d").eq("12-31")]
    return (
        out.sort_values(["htsc_code", "announce_date", "end_date"], kind="stable")
        .drop_duplicates(["htsc_code", "end_date", "announce_date"], keep="last")
        .reset_index(drop=True)
    )


def _build_q4_indicator_frame(income_df: pd.DataFrame, roe_df: pd.DataFrame) -> pd.DataFrame:
    """Advance known annual-report versions by announcement event, never by final version.

    announce_date preserves the current report's source date. indicator_asof_date
    is the availability date of the derived values, including older dependencies
    revised later. Neither date establishes an intraday publication timestamp.
    """
    income = _normalize_q4_versions(income_df, ["revenue"])
    roe = _normalize_q4_versions(roe_df, ["equity_roe", "net_roe", "du_return_on_equity"])
    events: list[tuple] = []
    for code, report, announced, revenue in income.itertuples(index=False, name=None):
        events.append((code, announced, report, "income", revenue, np.nan))
    for code, report, announced, equity, net, dupont in roe.itertuples(index=False, name=None):
        value = next((v for v in (equity, net, dupont) if pd.notna(v)), np.nan)
        events.append((code, announced, report, "roe", value, net))
    if not events:
        return _empty_indicator_frame()
    events.sort(key=lambda event: (event[0], event[1], event[2], event[3]))

    records: list[dict[str, Any]] = []
    for code, stock_events in groupby(events, key=lambda event: event[0]):
        known_income: dict[pd.Timestamp, tuple] = {}
        known_roe: dict[pd.Timestamp, tuple] = {}
        current_report = None
        for asof_date, daily_events in groupby(stock_events, key=lambda event: event[1]):
            # Apply all records from both sources before deriving this date's values.
            for _, announced, report, source, value, cut in daily_events:
                if source == "income":
                    known_income[report] = (announced, value)
                else:
                    known_roe[report] = (announced, value, cut)
                if current_report is None or report > current_report:
                    current_report = report

            inc = known_income.get(current_report)
            current_roe = known_roe.get(current_report)
            previous = known_income.get(current_report - pd.DateOffset(years=1))
            growth = np.nan
            if inc is not None and previous is not None and previous[1] != 0:
                growth = (inc[1] - previous[1]) / abs(previous[1]) * 100.0

            average_roe = np.nan
            if current_roe is not None:
                # Preserve the original last-five-reports / at-least-three-values definition.
                annual_values = pd.Series(
                    [known_roe[period][1] for period in sorted(known_roe) if period <= current_report],
                    dtype="float64",
                )
                average_roe = annual_values.rolling(window=5, min_periods=3).mean().iloc[-1]
            records.append({
                "htsc_code": code,
                "end_date": current_report,
                "announce_date": inc[0] if inc is not None else current_roe[0],
                "indicator_asof_date": asof_date,
                "roe": current_roe[1] if current_roe is not None else np.nan,
                "roe_5y_avg": average_roe,
                "weighted_roe": np.nan,
                "cut_roe": current_roe[2] if current_roe is not None else np.nan,
                "oper_revenue_yoy": growth if np.isfinite(growth) else np.nan,
            })
    return pd.DataFrame.from_records(records, columns=_empty_indicator_frame().columns)


def load_base_threshold_frames(
    codes: list[str],
    start_date: str,
    end_date: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    normalized_codes = sorted({str(c).strip().upper() for c in codes if str(c).strip()})
    if not normalized_codes:
        return _empty_valuation_frame(), _empty_indicator_frame()

    con = duckdb.connect(database=":memory:")
    placeholders = ", ".join("?" for _ in normalized_codes)
    params = list(normalized_codes)

    qmt_path = _merged_glob(QMT_FUNDAMENTAL_VALUATION_DIR)
    try:
        qmt_df = con.execute(
            f"""
            SELECT *
            FROM read_parquet(?, hive_partitioning=1, union_by_name=true)
            WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) IN ({placeholders})
            """,
            [qmt_path, *params],
        ).fetchdf()
        qmt_df["htsc_code"] = qmt_df["htsc_code"].astype(str).str.strip().str.upper()
        qmt_df["time"] = pd.to_datetime(qmt_df["time"], errors="coerce").dt.normalize()
        qmt_df = qmt_df[qmt_df["time"] <= pd.Timestamp(end_date).normalize()]
        qmt_df = _normalize_loaded_columns(qmt_df, _qmt_fundamental_frame_columns())

        valuation_df = qmt_df.rename(columns={"pe_ttm": "pettm"})[
            ["htsc_code", "time", "pettm", "pb"]
        ].copy()
        valuation_df["pe"] = pd.NA
        valuation_df = valuation_df[["htsc_code", "time", "pe", "pettm", "pb"]]

        income_df = _read_q4_income_frame(
            con,
            _merged_glob(QMT_INCOME_DIR),
            placeholders,
            params,
        )
        roe_df = _read_q4_roe_frame(
            con,
            _merged_glob(QMT_PERSHARE_INDEX_DIR),
            placeholders,
            params,
        )
        indicator_df = _build_q4_indicator_frame(income_df, roe_df)
    except Exception:
        return _empty_valuation_frame(), _empty_indicator_frame()

    try:
        valuation_df["htsc_code"] = valuation_df["htsc_code"].astype(str).str.strip().str.upper()
        valuation_df["time"] = pd.to_datetime(valuation_df["time"], errors="coerce").dt.normalize()
        valuation_df = valuation_df[valuation_df["time"] <= pd.Timestamp(end_date).normalize()]
        valuation_df = _normalize_loaded_columns(valuation_df, ["htsc_code", "time", "pe", "pettm", "pb"])
    except Exception:
        valuation_df = _empty_valuation_frame()

    try:
        indicator_df["htsc_code"] = indicator_df["htsc_code"].astype(str).str.strip().str.upper()
        indicator_df["end_date"] = pd.to_datetime(indicator_df["end_date"], errors="coerce").dt.normalize()
        if "announce_date" in indicator_df.columns:
            indicator_df["announce_date"] = pd.to_datetime(
                indicator_df["announce_date"], errors="coerce"
            ).dt.normalize()
        else:
            indicator_df["announce_date"] = pd.NaT
        effective_date = pd.to_datetime(indicator_df["indicator_asof_date"], errors="coerce").dt.normalize()
        indicator_df = indicator_df[effective_date <= pd.Timestamp(end_date).normalize()]
        indicator_df = _normalize_loaded_columns(
            indicator_df,
            ["htsc_code", "end_date", "announce_date", "indicator_asof_date", "roe", "roe_5y_avg", "weighted_roe", "cut_roe", "oper_revenue_yoy"],
        )
    except Exception:
        indicator_df = _empty_indicator_frame()

    return valuation_df, indicator_df


def _coerce_date_column(df: pd.DataFrame, column: str) -> pd.DataFrame:
    out = df.copy()
    out[column] = pd.to_datetime(out[column], errors="coerce").dt.normalize().astype("datetime64[ns]")
    return out.dropna(subset=[column])


def _numeric_column(df: pd.DataFrame, column: str) -> pd.Series:
    if column not in df.columns:
        return pd.Series(float("nan"), index=df.index, dtype="float64")
    return pd.to_numeric(df[column], errors="coerce")


def _prepare_base_frame(
    valuation_df: pd.DataFrame,
    indicator_df: pd.DataFrame,
) -> pd.DataFrame:
    valuation = valuation_df.copy()
    if valuation.empty:
        return pd.DataFrame(columns=["htsc_code", "time", "pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"])
    valuation["htsc_code"] = valuation["htsc_code"].astype(str).str.strip().str.upper()
    valuation = _coerce_date_column(valuation, "time")
    valuation["pe_filter"] = _numeric_column(valuation, "pe").combine_first(
        _numeric_column(valuation, "pettm")
    )
    valuation["pb_filter"] = _numeric_column(valuation, "pb")
    valuation = valuation.sort_values(["htsc_code", "time"])

    indicator = indicator_df.copy()
    if indicator.empty:
        valuation["roe_filter"] = pd.NA
        valuation["oper_revenue_yoy_filter"] = pd.NA
        return valuation[
            ["htsc_code", "time", "pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"]
        ]

    indicator["htsc_code"] = indicator["htsc_code"].astype(str).str.strip().str.upper()
    indicator = _coerce_date_column(indicator, "end_date")
    if "announce_date" in indicator.columns:
        indicator["announce_date"] = pd.to_datetime(
            indicator["announce_date"], errors="coerce"
        ).dt.normalize()
    else:
        indicator["announce_date"] = pd.NaT
    effective_source = indicator["announce_date"].copy()
    effective_source = effective_source.where(effective_source.notna(), indicator["end_date"])
    if "indicator_asof_date" in indicator.columns:
        # A present-but-unknown availability date must not fall back to an earlier source date.
        effective_source = pd.to_datetime(indicator["indicator_asof_date"], errors="coerce")
    indicator["effective_date"] = pd.to_datetime(
        effective_source,
        errors="coerce",
    ).dt.normalize().astype("datetime64[ns]")
    indicator["roe_filter"] = _numeric_column(indicator, "roe_5y_avg")
    for alt_col in ("roe", "weighted_roe", "cut_roe"):
        if alt_col in indicator.columns:
            indicator["roe_filter"] = indicator["roe_filter"].combine_first(
                _numeric_column(indicator, alt_col)
            )
    indicator["oper_revenue_yoy_filter"] = _numeric_column(indicator, "oper_revenue_yoy")
    indicator = indicator.dropna(subset=["effective_date"]).sort_values(
        ["htsc_code", "effective_date", "end_date"]
    )

    pieces: list[pd.DataFrame] = []
    for code, val_sub in valuation.groupby("htsc_code", sort=False):
        ind_sub = indicator[indicator["htsc_code"] == code]
        if ind_sub.empty:
            tmp = val_sub.copy()
            tmp["roe_filter"] = pd.NA
            tmp["oper_revenue_yoy_filter"] = pd.NA
            pieces.append(tmp)
            continue
        merged = pd.merge_asof(
            val_sub.sort_values("time"),
            ind_sub[
                ["effective_date", "roe_filter", "oper_revenue_yoy_filter"]
            ].sort_values("effective_date"),
            left_on="time",
            right_on="effective_date",
            direction="backward",
        )
        pieces.append(merged)

    if not pieces:
        return pd.DataFrame(columns=["htsc_code", "time", "pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"])
    base = pd.concat(pieces, ignore_index=True)
    return base[
        ["htsc_code", "time", "pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"]
    ]


def apply_base_threshold_filter(
    bt_df: pd.DataFrame,
    valuation_df: pd.DataFrame,
    indicator_df: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    out = bt_df.copy()
    if BUY_COL not in out.columns:
        out[BUY_COL] = np.nan
    out[BUY_COL] = pd.to_numeric(out[BUY_COL], errors="coerce").replace([np.inf, -np.inf], np.nan).astype(float)
    raw_buy_signals = int((out[BUY_COL] >= 1.0).sum())

    out["time"] = (
        pd.to_datetime(out["time"], errors="coerce")
        .dt.normalize()
        .astype("datetime64[ns]")
    )
    out["htsc_code"] = out["htsc_code"].astype(str).str.strip().str.upper()
    base = _prepare_base_frame(valuation_df, indicator_df)
    if base.empty:
        # 原买入已明确不成立时仍不买；原买入命中但财务条件未知时保留未知。
        out[BUY_COL] = out[BUY_COL].where(out[BUY_COL] < 1.0, np.nan)
        out["total_buy_signal"] = out[BUY_COL]
        return out, {
            "raw_buy_signals": raw_buy_signals,
            "kept_buy_signals": 0,
            "filtered_buy_signals": 0,
            "unknown_buy_signals": int(out[BUY_COL].isna().sum()),
            "matched_base_rows": 0,
        }

    pieces: list[pd.DataFrame] = []
    for code, sub in out.sort_values(["htsc_code", "time"]).groupby("htsc_code", sort=False):
        base_sub = base[base["htsc_code"] == code].sort_values("time")
        if base_sub.empty:
            tmp = sub.copy()
            for col in ("pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"):
                tmp[col] = float("nan")
            pieces.append(tmp)
            continue
        merged = pd.merge_asof(
            sub.sort_values("time"),
            base_sub[["time", "pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"]],
            on="time",
            direction="backward",
        )
        pieces.append(merged)

    merged_out = pd.concat(pieces, ignore_index=True) if pieces else out
    base_columns = ["pe_filter", "pb_filter", "roe_filter", "oper_revenue_yoy_filter"]
    for col in base_columns:
        merged_out[col] = pd.to_numeric(merged_out[col], errors="coerce").replace([np.inf, -np.inf], np.nan).astype(float)
    pe, pb, roe, growth = [merged_out[col] for col in base_columns]
    conditions = [
        ((pe > PE_MIN_THRESHOLD) & (pe < PE_THRESHOLD)).astype("boolean").mask(pe.isna(), pd.NA),
        (pb < PB_THRESHOLD).astype("boolean").mask(pb.isna(), pd.NA),
        (roe > ROE_THRESHOLD).astype("boolean").mask(roe.isna(), pd.NA),
        (growth > OPER_REVENUE_YOY_THRESHOLD).astype("boolean").mask(growth.isna(), pd.NA),
    ]
    pass_mask = conditions[0]
    for condition in conditions[1:]:
        pass_mask = pass_mask & condition
    raw_buy = merged_out[BUY_COL].copy()
    buy_hit = (raw_buy >= 1.0).astype("boolean").mask(raw_buy.isna(), pd.NA)
    final_hit = buy_hit & pass_mask
    filtered_count = int(((raw_buy >= 1.0) & final_hit.eq(False).fillna(False)).sum())
    merged_out[BUY_COL] = raw_buy.where(pass_mask.fillna(False), 0.0).mask(final_hit.isna(), np.nan)
    merged_out["total_buy_signal"] = merged_out[BUY_COL]
    kept_buy_signals = int((merged_out[BUY_COL] >= 1.0).sum())
    stats = {
        "raw_buy_signals": raw_buy_signals,
        "kept_buy_signals": kept_buy_signals,
        "filtered_buy_signals": filtered_count,
        "unknown_buy_signals": int(merged_out[BUY_COL].isna().sum()),
        "matched_base_rows": int(merged_out[base_columns].notna().any(axis=1).sum()),
        "thresholds": {
            "pe_gt": PE_MIN_THRESHOLD,
            "pe_lt": PE_THRESHOLD,
            "pb_lt": PB_THRESHOLD,
            "roe_gt": ROE_THRESHOLD,
            "oper_revenue_yoy_gt": OPER_REVENUE_YOY_THRESHOLD,
        },
    }
    return merged_out.sort_values(["time", "htsc_code"]).reset_index(drop=True), stats
