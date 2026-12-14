"""博闻助手可调用的只读本地查询。参数与数据来源由工作台确定。"""
from datetime import date, datetime, timedelta, timezone
import json
import http.client
import math
from pathlib import Path
import re
import sqlite3
import time
from contextlib import closing
from urllib.parse import urlencode


CATALOG = {
    "catalog": "查看可浏览的数据和字段",
    "datasets": "发现可加工的本地业务数据。q 可搜表/因子标识，offset、limit 翻页；传 table 查看字段。new_signals_30 为完整去重表。",
    "analyze": "在本机对完整筛选输入做关联、计算、分组、排序、去重或窗口统计。inputs 为1至3个 {table,fields:[字段],start?,end?,code?}，按顺序称 t1,t2,t3；sql 为一条 SQLite SELECT。例：inputs=[{\"table\":\"new_signals_30\",\"fields\":[\"name\",\"count\"]}]，sql=SELECT name,count FROM t1 ORDER BY count DESC。limit 只限制展示行数。",
    "find_stock": "按股票名、拼音或代码搜索，参数 q",
    "find_factor": "按中文名称或字段ID搜索因子目录，参数 q，可空；可用 offset 翻页",
    "bars": "股票日K：日期、开高低收、成交量。code，选填 start、end、limit、chart",
    "factor": "个股因子日值：先用 find_factor 获取真实 ID。code、factor，选填 start、end、limit、chart",
    "financials": "股票的最近报告期、财务指标和估值快照，参数 code",
    "events": "股票已入库的波峰波谷事件证据，参数 code，选填 start、end、limit",
    "intraday": "盘中曾命中股票数和运行状态，可选 code 查看该股当天的命中记录",
    "new_signals_30": "最近30个交易日新增信号，按股票去重。含首次、最近、新增天数、具体日期与信号。可选 code、end、offset、limit。默认最近新增优先，sort=days 按新增天数降序。",
    "business": "业务表目录及可读取字段；无参数列出表，可指定 table 查看字段",
    "records": "查询业务数据值。table、code；选填 fields（最多10列）、start、end、limit。分钟数据默认取最近31个自然日",
    "find_sector": "按行业、概念名或板块代码检索，q 可空，支持 offset 翻页",
    "members": "同花顺板块成分股，参数 code（如 881101.THS），选填 limit 和 offset",
}

DATA = Path("D:/database")
MORPH = DATA / "signal_daily_形态/candlestick_no_vol/morph_candlestick_manifest.json"
TABLES = {
    "stock_daily": ("股票日线", "stock_basic_data_daily", "time"),
    "stock_minute": ("股票分钟行情", "stock_basic_data_mins", "time"),
    "index_daily": ("指数与板块日线", "index_data_daily", "time"),
    "etf_daily": ("ETF 日线", "ETF_basic_data_daily", "time"),
    "turnover": ("换手率、股本和市值", "qmt_turnover_data", "time"),
    "adjustment": ("每日复权因子", "stock_adj_daily/adj_factor_daily", "time"),
    "valuation": ("历史估值", "qmt_company_data/table=factor_fundamental_valuation", "time"),
    "balance": ("资产负债表", "qmt_company_data/table=Balance", "report_date"),
    "income": ("利润表", "qmt_company_data/table=Income", "report_date"),
    "cashflow": ("现金流量表", "qmt_company_data/table=CashFlow", "report_date"),
    "capital": ("股本", "qmt_company_data/table=Capital", "report_date"),
    "per_share": ("每股指标", "qmt_company_data/table=PershareIndex", "report_date"),
}


def _morph_index():
    # manifest 同时包含技术说明；对模型只提供已发布形态的标识、显示名和级别。
    if not MORPH.is_file():
        return {}
    patterns = json.loads(MORPH.read_text(encoding="utf-8-sig"))["patterns"]
    return {"morph:" + key: (key, item.get("display_name") or key, item["level"])
            for key, item in patterns.items() if item.get("level") in ("level1", "level2", "level3")}


def _table_result(action, args, limit):
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = args.get("table")
    if action == "business" and not table:
        return {key: info[0] for key, info in TABLES.items()}, "已开放业务表目录", None
    if not isinstance(table, str) or table not in TABLES:
        raise ValueError("未知业务表，请用 business 查询表 ID")
    title, folder, axis = TABLES[table]
    base = DATA / folder
    pattern = "year=????/month=??/" + ("day=??/" if table == "stock_minute" else "") + "merged.parquet"
    files = sorted(base.glob(pattern), reverse=True)
    if not files:
        raise ValueError("该表暂无已发布数据")
    schema = pq.read_schema(files[0])
    fields = [f.name for f in schema if (pa.types.is_integer(f.type) or pa.types.is_floating(f.type)
              or pa.types.is_decimal(f.type) or pa.types.is_date(f.type) or pa.types.is_timestamp(f.type))
              and f.name != "updated_at"]
    if action == "business":
        return {"table": table, "name": title, "date_field": axis, "fields": fields}, f"{title} · 业务字段", None
    code = str(args.get("code", "")).strip().upper()
    if not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ|THS)", code):
        raise ValueError("请提供完整证券代码")
    selected = args.get("fields", [f for f in fields if f != axis][:8])
    if not isinstance(selected, list) or len(selected) > 10 or any(f not in fields for f in selected):
        raise ValueError("仅可选择该业务表已登记的数值和日期字段")
    cols = list(dict.fromkeys([axis, *selected]))
    end = date.fromisoformat(str(args["end"])) if args.get("end") else date.today()
    start = date.fromisoformat(str(args["start"])) if args.get("start") else (
        end - timedelta(days=30) if table == "stock_minute" else date.min)
    if end < start or (table == "stock_minute" and (end - start).days > 30):
        raise ValueError("日期范围无效；分钟数据请按最多31个自然日分段读取")
    import duckdb
    rows = []
    # 固定表路径、固定分区文件名；SQL 仅拼接已核验的物理列名，筛选值全部绑定。
    with duckdb.connect(":memory:", config={"threads": 1}) as conn:
        for file in files:
            parts = file.relative_to(base).parts
            month = parts[0][5:] + "-" + parts[1][6:]
            if month < start.isoformat()[:7] or month > end.isoformat()[:7]:
                continue
            if table == "stock_minute" and not start.isoformat() <= month + "-" + parts[2][4:] <= end.isoformat():
                continue
            if not file.resolve().is_relative_to(base.resolve()):
                continue
            available = pq.ParquetFile(file).schema_arrow.names
            projection = ", ".join(('' if f in available else 'NULL AS ') + '"' + f.replace('"', '""') + '"' for f in cols)
            result = conn.execute(f'SELECT {projection} FROM read_parquet(?) WHERE htsc_code=? '
                                  f'AND CAST("{axis}" AS DATE) BETWEEN ? AND ? ORDER BY "{axis}" DESC LIMIT ?',
                                  [str(file), code, start, end, limit - len(rows)]).fetchall()
            for record in result:
                row = {}
                for key, value in zip(cols, record):
                    if isinstance(value, (date, datetime)):
                        value = value.isoformat()
                    elif value is not None and not isinstance(value, (int, float)):
                        value = float(value)
                    row[key] = None if isinstance(value, float) and not math.isfinite(value) else value
                rows.append(row)
            if len(rows) >= limit:
                break
    rows.reverse()
    return {"code": code, "date_field": axis, "rows": rows}, f"{title} · {code} · {len(rows)} 条", None


def _compact_dates(args):
    params = {}
    for field, key in (("start", "from"), ("end", "to")):
        if args.get(field):
            day = date.fromisoformat(str(args[field]))
            ts = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
            params[key] = ts + (86399 if key == "to" else 0)
    if params.get("from", 0) > params.get("to", float("inf")):
        raise ValueError("开始日期晚于截止日期")
    return params


def _new_signal_window(args, read_json, intraday_port, context, limit):
    state = read_json(intraday_port, "/api/status")
    current = state["current_trading_day"]
    end = date.fromisoformat(str(args.get("end") or context.get("end") or current))
    if end.isoformat() > current:
        raise ValueError(f"截止日期最晚可选 {current}")
    names = {s["key"]: ("次强买入信号" if s["key"] == "total_buy_signal" else s["name"])
             for s in state["available_signals"]}
    selected = context.get("signals")
    if selected is None:
        selected = [key for key, name in names.items() if not key.startswith("hong_") and "洪" not in name]
    if not isinstance(selected, list) or not all(isinstance(k, str) and k in names for k in selected):
        raise ValueError("信号筛选已变更，请刷新盘中信号页面")
    if not selected:
        raise ValueError("当前没有勾选信号，请先在盘中信号页的“信号筛选”中选择")
    code = str(args.get("code") or "").strip().upper()
    if code and not re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", code):
        raise ValueError("请提供含交易所的股票代码")
    sort = args.get("sort", "recent")
    if sort not in ("recent", "days"):
        raise ValueError("排序支持 recent 或 days")
    offset = max(0, int(args.get("offset", 0)))
    stamp = int(datetime.combine(end, datetime.min.time(), timezone.utc).timestamp())
    recorded = set(state.get("available_signal_days") or [])
    for index in ("000001.SH", "399001.SZ"):
        try:
            params = urlencode({"code": index, "from": stamp - 96 * 86400, "to": stamp + 86399, "limit": 96})
            bars = read_json(8000, "/api/market/index/bars?" + params)["bars"]
            days = {datetime.fromtimestamp(b["time"], timezone.utc).date().isoformat() for b in bars
                    if isinstance(b.get("time"), (int, float)) and math.isfinite(b["time"])
                    and isinstance(b.get("close"), (int, float)) and math.isfinite(b["close"]) and b["close"] > 0}
            if end.isoformat() == current and (current in recorded or (state.get("last_quote_at") or "")[:10] == current):
                days.add(current)
            ordered = sorted(d for d in days if d <= end.isoformat())[-31:]
            if len(ordered) != 31 or any(ordered[0] < d <= end.isoformat() and d not in days for d in recorded):
                raise ValueError("指数交易日历不足或未覆盖已知信号日期")
            break
        except (ValueError, OSError, RuntimeError, http.client.HTTPException) as error:
            if index == "399001.SZ":
                raise ValueError(f"无法核实最近30个交易日及首日比较基准：{error}") from error
    stocks, issues = {}, []
    read_days = 0
    signals = ",".join(sorted(set(selected)))
    for previous, day in zip(ordered, ordered[1:]):
        params = urlencode({"day": day, "baseline_day": previous, "signals": signals})
        try:
            data = read_json(8000, "/api/market/intraday-new-signals?" + params)
            if data.get("day") != day or data.get("baseline_day") != previous or not isinstance(data.get("stocks"), list):
                raise ValueError("交易日或股票列表不匹配")
        except (ValueError, OSError, RuntimeError, http.client.HTTPException) as error:
            issues.append(f"{day} 未计入：{error}")
            continue
        read_days += 1
        meta = data.get("meta", {})
        if meta.get("unavailable_current_signals"):
            issues.append(day + " 缺少当日值：" + "、".join(names[k] for k in meta["unavailable_current_signals"]))
        if meta.get("unknown_previous_count"):
            issues.append(f"{day} 有 {meta['unknown_previous_count']} 只股票缺少前日完整值，已排除")
        for item in data["stocks"]:
            ticker = item["htsc_code"]
            row = stocks.setdefault(ticker, {"code": ticker, "name": "", "dates": [], "signals": set()})
            if item.get("stock_name"):
                row["name"] = item["stock_name"]
            if not row["dates"] or row["dates"][-1] != day:
                row["dates"].append(day)
            row["signals"].update(names[s["key"]] for s in item["signals"])
    rows = [stocks[code]] if code in stocks else ([] if code else list(stocks.values()))
    rows.sort(key=lambda r: r["code"])
    rows.sort(key=lambda r: len(r["dates"]) if sort == "days" else r["dates"][-1], reverse=True)
    page = [dict(r, first=r["dates"][0], last=r["dates"][-1], count=len(r["dates"]), signals=sorted(r["signals"]))
            for r in rows[offset:offset + limit]]
    result = {"start": ordered[1], "end": ordered[-1], "read_days": read_days, "issues": issues,
              "selected": [names[k] for k in selected], "total": len(stocks), "matched": len(rows),
              "offset": offset, "rows": page}
    return result, f"盘中信号 · 30个交易日新增信号 · {ordered[1]} 至 {ordered[-1]}", None


# 关系库只登记业务结果表，模型定义、账户配置和运行日志留在库内。
RESULT_TABLES = {
    **{"style:" + t: ("风格模型 " + t, "style_portfolio_monitor/style_monitor.duckdb", t, "trade_date")
       for t in ("index_daily", "index_weight_daily", "nav_daily", "position_daily", "trade_log")},
    **{"hits:" + t: ("盘中命中 " + t, "intraday_signal_web/signal_hits.sqlite", t, "trading_day")
       for t in ("first_hits", "latest_hits")},
    **{"trade:" + t: ("交易结果 " + t, "intraday_trade/trade.db", t, axis)
       for t, axis in (("trades","created_at"), ("positions","trade_date"), ("orders","submitted_at"), ("ledger","created_at"))}
}


def _analysis_sources():
    month = "year=????/month=??/merged.parquet"
    minute = "year=????/month=??/day=??/merged.parquet"
    sources = {key: (name, DATA / folder, minute if key == "stock_minute" else month, axis)
               for key, (name, folder, axis) in TABLES.items()}
    for key, name, folder, pattern, axis in [
        ("index_minute", "指数分钟线", "index_data_mins", minute, "time"),
        ("fans", "人气粉丝历史", "stock_fans_history", month, "date"),
        ("events", "波峰波谷事件", "peak_valley_events", month, "signal_date"),
        ("raw_adjustment", "原始复权事件", "stock_adj_daily_raw", month, "event_date"),
        ("etf_members", "ETF板块成分", "ETF_sector_members", "etf_sector_members.parquet", ""),
        ("etf_list", "ETF清单", "ETF_sector_members", "etf_universe.parquet", ""),
        ("sector_labels", "板块事后标签", "sector_peak_valley_ml/labels", month, "time"),
        ("morph_events", "K线形态事件", "signal_daily_形态/candlestick_no_vol/events", month, "time"),
        ("adj_segments", "复权分段", "stock_adj_daily", "adj_factor_segments.parquet", ""),
        ("adj_wide", "复权宽表", "stock_adj_daily/wide_xdy", month, ""),
    ]:
        sources[key] = (name, DATA / folder, pattern, axis)
    for prefix, name, base in [("factor", "正式因子", DATA / "signal_daily"),
                               ("label", "事后标签", DATA / "signal_daily_label"),
                               ("morph", "K线形态", MORPH.parent)]:
        for folder in base.glob("factor=*"):
            factor = folder.name[7:]
            sources[f"{prefix}:{factor}"] = (name + " " + factor, folder, month, "time")
    for folder in (DATA / "stock_portfolio_data_daily").glob("run_tag=*"):
        sources["portfolio:" + folder.name[8:]] = ("组合日线 " + folder.name[8:], folder, month, "time")
    for file in (DATA / "bs_dialy").glob("*.parquet"):
        sources["backtest:" + file.stem] = ("回测结果 " + file.stem, file.parent, file.name, "")
    for table in ("assessments", "claims", "claim_evidence_links", "company_business_profiles",
                  "constituent_snapshots_eligible", "constituent_snapshots_raw", "dimension_scores",
                  "evidence", "forecasts", "market_features", "sector_member_aggregates"):
        sources["sector:" + table] = ("板块研究 " + table, DATA / "sector_information" / table,
                                       "analysis_date=*/*.parquet", "analysis_date")
    for base in ("knowledge_graph_indicators", "knowledge_graph_timeseries"):
        for file in (DATA/base).glob("dataset=*/*.parquet"):
            sources[base + ":" + file.parent.name[8:] + ":" + file.stem] = (file.stem, file.parent, file.name, "")
    for table in ("sector_probability_history_15", "sector_signal_diagnostics_history"):
        base = Path(__file__).resolve().parents[1] / "outputs/sector_peak_valley_ml/stage_ax_daily_signal"
        sources[table] = ("板块模型 " + table, base / table, month, "time") if (base/table).is_dir() else (
            "板块模型 " + table, base, table + ".parquet", "time")
    master = DATA / "security_master"
    if (master/"latest.json").is_file():
        snapshot = json.loads((master/"latest.json").read_text(encoding="utf-8-sig")).get("parquet", "")
        if re.fullmatch(r"date=[\d-]+/run=[0-9a-f]+/securities\.parquet", snapshot):
            sources["securities"] = ("证券清单", master, snapshot, "")
    sources["new_signals_30"] = ("30个交易日新增信号", None, None, "")
    for key, (title, filename, table, axis) in RESULT_TABLES.items():
        if (DATA/filename).is_file():
            sources[key] = (title, DATA/filename, table, axis)
    return sources


def _analysis_files(spec, start=None, end=None):
    _, folder, pattern, _ = spec
    # 行情/因子按交易年月分区。财务和研究表保留自身日期语义。
    if pattern.startswith("year=") and spec[3] == "time" and start and end:
        cursor = start.replace(day=1)
        files = []
        while cursor <= end:
            sub = pattern.replace("????", f"{cursor.year:04d}", 1).replace("??", f"{cursor.month:02d}", 1)
            files.extend(folder.glob(sub))
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        return sorted(files)
    return sorted(folder.glob(pattern))


def _analysis_fields(table, spec, files):
    if table == "new_signals_30":
        return ["code", "name", "first", "last", "count", "dates", "signals"]
    if table in RESULT_TABLES:
        fields, _ = _read_result_table(spec, [], {}, 0)
        return fields
    if not files:
        raise ValueError("该数据集在指定范围没有已发布文件")
    import pyarrow.parquet as pq
    return [key for key in pq.read_schema(files[-1]).names if not key.startswith("_") and
            not re.search(r"(?:password|api_key|secret|token|script|source_code|formula|file_path)", key, re.I)]


def _quote_column(name):
    return '"' + name.replace('"', '""') + '"'


def _read_result_table(spec, fields, entry, budget):
    _, path, name, axis = spec
    if path.suffix == ".duckdb":
        import duckdb
        conn = duckdb.connect(str(path), read_only=True)
    else:
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    with closing(conn):
        table = _quote_column(name)
        schema = conn.execute(f"SELECT * FROM {table} LIMIT 0").description
        available = [s[0] for s in schema if s[0] not in ("account_id", "broker_order_id", "remark", "status_message")]
        if not fields:
            return available, []
        where, params = [], []
        if entry.get("code"):
            code_field = next((f for f in ("htsc_code","stock_code") if f in available), None)
            if not code_field:
                raise ValueError("此业务表没有证券代码字段")
            where.append(_quote_column(code_field) + " = ?")
            params.append(str(entry["code"]).upper())
        for key, op in (("start",">="), ("end","<=")):
            if entry.get(key):
                where.append(f"substr(CAST({_quote_column(axis)} AS VARCHAR),1,10) {op} ?")
                params.append(date.fromisoformat(str(entry[key])).isoformat())
        clause = " WHERE " + " AND ".join(where) if where else ""
        cols = ", ".join(_quote_column(f) for f in fields)
        return available, conn.execute(f"SELECT {cols} FROM {table}{clause} LIMIT ?", [*params,budget+1]).fetchall()


def _analysis_query(args, sources, read_json, intraday_port, context, limit):
    import duckdb
    inputs, sql = args.get("inputs"), args.get("sql")
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= 3 or not isinstance(sql, str) or len(sql) > 6000:
        raise ValueError("请给出1至3份输入和一条 SELECT 查询")
    if not re.match(r"\s*(?:SELECT|WITH)\b", sql, re.I):
        raise ValueError("只支持查询本次输入的 SELECT")
    info, notes = [], []
    budget = 200000
    with closing(sqlite3.connect(":memory:")) as mem:
        mem.execute("PRAGMA temp_store=MEMORY")
        for i, entry in enumerate(inputs, 1):
            if not isinstance(entry, dict) or not isinstance(entry.get("table"), str) or entry["table"] not in sources:
                raise ValueError("输入表不在业务目录中，请先查 datasets")
            table = entry["table"]
            spec = sources[table]
            start = date.fromisoformat(str(entry["start"])) if entry.get("start") else None
            end = date.fromisoformat(str(entry["end"])) if entry.get("end") else None
            if start and end and start > end:
                raise ValueError("开始日期晚于截止日期")
            files = _analysis_files(spec, start, end) if spec[1] and table not in RESULT_TABLES else []
            available = _analysis_fields(table, spec, files)
            fields = entry.get("fields")
            if not isinstance(fields, list) or not 1 <= len(fields) <= 15 or any(
                    not isinstance(f, str) or f not in available for f in fields) or len(set(fields)) != len(fields):
                raise ValueError("请选择1至15个不重复的已发布字段，可用 datasets 查字段")
            columns = ", ".join(_quote_column(f) for f in fields)
            if table == "new_signals_30":
                if start:
                    raise ValueError("30个交易日窗口只需 end；可在 SELECT 中按首次或最近日期筛选")
                data, source, _ = _new_signal_window(entry, read_json, intraday_port, context, 1000000)
                rows = [tuple(r[f] for f in fields) for r in data["rows"]]
                notes.append(f"{source}，已核实 {data['read_days']}/30 日，数据缺项 {len(data['issues'])} 项")
            elif table in RESULT_TABLES:
                _, rows = _read_result_table(spec, fields, entry, budget)
            else:
                predicate, params = [], [[str(f) for f in files]]
                if entry.get("code"):
                    code_field = next((f for f in ("htsc_code","stock_code","sector_code","code") if f in available), None)
                    if not code_field:
                        raise ValueError("本表没有证券代码字段")
                    predicate.append(_quote_column(code_field) + " = ?")
                    params.append(str(entry["code"]).upper())
                if start or end:
                    axis = spec[3]
                    if axis not in available:
                        raise ValueError("本表没有默认日期字段，请在 SELECT 中按具体日期字段筛选")
                    import pyarrow as pa
                    import pyarrow.parquet as pq
                    col = _quote_column(axis)
                    if pa.types.is_integer(pq.read_schema(files[-1]).field(axis).type):
                        col = f"to_timestamp({col})"
                    for bound, op in ((start, ">="), (end, "<=")):
                        if bound:
                            predicate.append(f"CAST({col} AS DATE) {op} ?")
                            params.append(bound)
                where = " WHERE " + " AND ".join(predicate) if predicate else ""
                with duckdb.connect(":memory:", config={"threads":2}) as reader:
                    try:
                        rows = reader.execute(f"SELECT {columns} FROM read_parquet(?, union_by_name=true, hive_partitioning=false)"
                                              + where + " LIMIT ?", [*params, budget + 1]).fetchall()
                    except duckdb.Error as error:
                        raise ValueError(f"{table} 的字段或日期无法读取，请检查字段及范围") from error
            if len(rows) > budget:
                raise ValueError("本次输入超过20万行，请加日期或股票条件分段计算；本次未用截断样本计算")
            budget -= len(rows)
            mem.execute(f"CREATE TABLE t{i} ({columns})")
            def cell(v):
                if isinstance(v, (list, dict)):
                    return json.dumps(v, ensure_ascii=False, default=str)
                if isinstance(v, (date, datetime)):
                    return v.isoformat()
                return v if v is None or isinstance(v, (int, float, str)) else str(v)
            mem.executemany(f"INSERT INTO t{i} VALUES ({','.join('?' for _ in fields)})",
                            (tuple(cell(v) for v in row) for row in rows))
            info.append(f"t{i}={table}（{len(rows)} 行）")
        aliases = {f"t{i+1}" for i in range(len(inputs))}
        functions = set("abs avg count sum total min max round coalesce ifnull nullif cast date datetime strftime julianday "
                        "substr length trim lower upper like glob rank dense_rank row_number lag lead first_value last_value "
                        "ntile percent_rank cume_dist instr replace".split())
        def authorize(action, first, second, db, trigger):
            allowed = (action == sqlite3.SQLITE_SELECT or (action == sqlite3.SQLITE_READ and first in aliases)
                       or (action == sqlite3.SQLITE_FUNCTION and second in functions))
            return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY
        mem.execute("PRAGMA query_only=ON")
        mem.set_authorizer(authorize)
        deadline = time.monotonic() + 8
        mem.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
        try:
            cursor = mem.execute(sql)
            columns = [c[0] for c in cursor.description]
            if len(columns) > 30:
                raise ValueError("请将结果缩小到30列以内")
            output = cursor.fetchmany(limit+1)
        except sqlite3.Error as error:
            raise ValueError(f"加工查询未完成：{error}") from error
    return {"columns": columns, "rows": [list(row) for row in output[:limit]], "has_more": len(output)>limit,
            "inputs": info, "coverage": notes}, "本地业务数据加工 · " + "；".join(info + notes), None


def query_local(action, args, read_json, intraday_port=8091, *, signal_window=None):
    """返回精简数据、可核对的来源说明，以及按请求生成的绘图点。"""
    if action not in CATALOG or not isinstance(args, dict):
        raise ValueError("未知查询，请从目录选择工具")
    if set(args) - {"q", "limit", "offset", "code", "factor", "start", "end", "chart", "table", "fields", "sort", "inputs", "sql"}:
        raise ValueError("仅支持业务字段查询参数")
    if action == "catalog":
        return CATALOG, "工作台 · 本地数据目录", None
    limit = int(args.get("limit", 30))
    if not 1 <= limit <= 120:
        raise ValueError("单次查询 limit 为 1 至 120，较长区间请分次读取")
    q = str(args.get("q", "")).strip()[:100]
    if action in ("datasets", "analyze"):
        sources = _analysis_sources()
        if action == "analyze":
            return _analysis_query(args, sources, read_json, intraday_port, signal_window or {}, limit)
        table = args.get("table")
        if table:
            if not isinstance(table, str) or table not in sources:
                raise ValueError("数据集未登记")
            spec = sources[table]
            fields = _analysis_fields(table, spec, _analysis_files(spec) if spec[1] and table not in RESULT_TABLES else [])
            return {"table": table, "name": spec[0], "fields": fields, "date_field": spec[3]}, "业务数据字段目录", None
        matches = [{"table": k, "name": v[0]} for k,v in sources.items() if q.casefold() in (k+" "+v[0]).casefold()]
        offset = max(0, int(args.get("offset", 0)))
        return {"total": len(matches), "rows": matches[offset:offset+limit]}, "业务数据集目录", None
    if action == "new_signals_30":
        return _new_signal_window(args, read_json, intraday_port, signal_window or {}, limit)
    if action in ("business", "records"):
        return _table_result(action, args, limit)
    if action in ("find_sector", "members"):
        if action == "find_sector":
            rows = read_json(8000, "/api/market/sector-list")["items"]
            rows = [row for row in rows if q in (row["code"] + row["name"])]
            title = "板块目录"
        else:
            sector = str(args.get("code", "")).upper()
            if not re.fullmatch(r"(?:881|882|885|886)\d{3}\.THS", sector):
                raise ValueError("请先从板块目录选择板块代码")
            rows = read_json(8000, "/api/market/sector-constituents?" + urlencode({"sector_code": sector}))["items"]
            title = sector + " · 板块成分"
        offset = max(0, int(args.get("offset", 0)))
        return {"total": len(rows), "rows": [{"code": r["code"], "name": r["name"]} for r in rows[offset:offset+limit]]}, title, None
    if action == "find_stock":
        if not q:
            raise ValueError("请提供股票名称或代码关键词")
        rows = read_json(8000, "/api/market/codes/search?" + urlencode({"q": q, "interval": "1day", "limit": min(limit, 20)}))
        items = [{"code": x["code"], "name": x.get("name")} for x in rows["items"]]
        return items, f"证券目录 · {q} · 返回 {len(items)} 项", None
    if action == "find_factor":
        catalog = read_json(8000, "/api/market/factors?interval=1day")
        labels = catalog.get("factor_labels", {})
        matches = [{"id": f, "name": labels.get(f, f)} for f in catalog["factors"]
                   if q.casefold() in (f + " " + str(labels.get(f, ""))).casefold()]
        matches.extend({"id": key, "name": name, "type": "K线形态",
                        "published": (MORPH.parent / ("factor=" + pattern)).is_dir()}
                       for key, (pattern, name, _) in _morph_index().items()
                       if q.casefold() in (key + " " + name + " K线形态").casefold())
        offset = max(0, int(args.get("offset", 0)))
        rows = matches[offset:offset + min(limit, 30)]
        return {"total": len(matches), "offset": offset, "rows": rows}, f"因子目录 · {q or '全部'} · 匹配 {len(matches)} 项", None

    code = str(args.get("code", "")).strip().upper()
    code_pattern = r"\d{6}\.(?:SH|SZ|BJ|THS)" if action == "factor" else r"\d{6}\.(?:SH|SZ|BJ)"
    if (code or action != "intraday") and not re.fullmatch(code_pattern, code):
        raise ValueError("需要含交易所的股票代码，可以先用 find_stock 查询")
    if action == "intraday":
        data = read_json(intraday_port, "/api/status")
        result = {k: data.get(k) for k in ("trading_day", "count", "status", "last_calculated_at")}
        if code:
            row = next((r for r in data.get("stocks", []) if r.get("htsc_code") == code), None)
            result.update(code=code, recorded_signals=row.get("signals", []) if row else [])
        return result, f"盘中曾命中记录 · {data.get('trading_day')} {code}", None
    if action == "financials":
        data = read_json(8000, "/api/market/fundamental?" + urlencode({"code": code}))
        meta = data["meta"]
        return {"name": meta.get("name"), "report": meta.get("latest_report"), "as_of": meta.get("data_as_of"),
                "估值": data.get("valuation_snapshot"), "指标": (data.get("overview") or {}).get("kpis", [])}, (
                    f"{code} · 基本面 · {meta.get('latest_report')} · 数据截至 {meta.get('data_as_of')}"), None
    params = {"code": code, **_compact_dates(args)}
    if action == "events":
        data = read_json(8000, "/api/market/peak-valley-events?" + urlencode(params))
        latest = sorted(data["events"], key=lambda r: str(r.get("signal_date", "")), reverse=True)[:min(12, limit)]
        rows = [{k: str(r.get(k) or "")[:320] for k in ("signal_date", "key_driver", "description", "source_title_1")}
                for r in latest]
        return rows, f"{code} · 已入库事件 · 返回 {len(rows)} 条", None
    params.update(interval="1day", limit=limit)
    if action == "factor":
        factor = args.get("factor")
        if isinstance(factor, str) and factor.startswith("morph:"):
            info = _morph_index().get(factor)
            if not info:
                raise ValueError("未知形态因子 ID")
            key, label, level = info
            data = read_json(8000, "/api/market/morph-candlestick?" + urlencode({**params, "level": level, "fields": "patterns"}))
            raw = data["patterns"].get(key, [])
        else:
            catalog = read_json(8000, "/api/market/factors?interval=1day")
            if not isinstance(factor, str) or factor not in catalog["factors"]:
                raise ValueError("本地目录中没有该因子 ID，请用 find_factor 搜索")
            params["factor"] = factor
            label = str(catalog.get("factor_labels", {}).get(factor, factor))
            raw = read_json(8000, "/api/market/signal?" + urlencode(params))["signals"]
        fields, plot_field = ("value",), "value"
    else:
        params["adjust"] = "none"
        label = "不复权收盘价（元）"
        raw = read_json(8000, "/api/market/bars?" + urlencode(params))["bars"]
        fields, plot_field = ("open", "high", "low", "close", "volume"), "close"
    rows = []
    for r in sorted(raw, key=lambda x: x["time"])[-limit:]:
        row = {"date": datetime.fromtimestamp(r["time"], timezone.utc).date().isoformat()}
        for field in fields:
            value = r.get(field)
            row[field] = value if isinstance(value, (int, float)) and math.isfinite(value) else None
        rows.append(row)
    source = f"{code} · {label} · " + (f"{rows[0]['date']} 至 {rows[-1]['date']}，{len(rows)} 条" if rows else "无记录")
    chart = None
    if args.get("chart") is True and any(r[plot_field] is not None for r in rows):
        chart = {"title": f"{code} · {label}", "points": [[r["date"], r[plot_field]] for r in rows]}
    return rows, source, chart
