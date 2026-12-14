"""量化因子主图使用的同花顺行业成分和指数收盘点位。"""

import csv
import json
import math
import re
import time
from datetime import date, datetime, timezone
from functools import lru_cache
from io import TextIOWrapper
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile


ARCHIVE = Path("D:/database/sector_information/snapshot_archive")


@lru_cache(maxsize=2)
def _membership(path, mtime, prefix):
    by_stock = {}
    level = "同花顺软件一级" if prefix == "881" else "同花顺软件二级"
    with ZipFile(path) as archive, archive.open("同花顺软件板块成分股.csv") as raw:
        for row in csv.DictReader(TextIOWrapper(raw, encoding="utf-8-sig")):
            code = row["指数代码"]
            if row["软件级别"] == level and re.fullmatch(prefix + r"\d{3}", code):
                by_stock.setdefault(row["股票代码"], {})[code] = row["板块名称"]
    return by_stock


@lru_cache(maxsize=256)
def _year_closes(code, interval, year, refresh_bucket):
    if code.startswith("881") and interval == "1day":
        from market_data_service import MarketDataNotFoundError, query_index_market_bars

        start = int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp())
        end = int(datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp()) - 1
        try:
            bars = query_index_market_bars(code + ".THS", start, end, limit=366)["bars"]
        except MarketDataNotFoundError:
            bars = []
        if bars:
            return {
                datetime.fromtimestamp(bar["time"], timezone.utc).strftime("%Y%m%d"): bar["close"]
                for bar in bars if bar["close"] is not None and math.isfinite(bar["close"]) and bar["close"] > 0
            }
    period = "00" if interval == "1day" else "60"
    url = f"https://d.10jqka.com.cn/v6/line/48_{code}/{period}/{year}.js"
    request = Request(url, headers={"Referer": "https://q.10jqka.com.cn/", "User-Agent": "Mozilla/5.0"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=8) as response:
                body = response.read()
            break
        except HTTPError as exc:
            if exc.code == 404:
                return {}
            if attempt or exc.code < 500:
                raise
        except OSError:
            if attempt:
                raise
    data = json.loads(body[body.index(b"{"):body.rindex(b"}") + 1])["data"]
    closes = {}
    stamp_length = 8 if interval == "1day" else 12
    for record in data.split(";"):
        fields = record.split(",")
        if len(fields) < 5 or not fields[4]:
            continue
        stamp = fields[0]
        value = float(fields[4])
        if len(stamp) == stamp_length and stamp.isdigit() and math.isfinite(value) and value > 0:
            closes[stamp] = value
    return closes


def sector_curves(stock, interval, start, end, *, prefix="884"):
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", stock) or interval not in ("1day", "1min"):
        raise ValueError("股票代码或周期无效")
    try:
        first, last = (datetime.strptime(value, "%Y%m%d").date() for value in (start, end))
    except ValueError as exc:
        raise ValueError("日期无效") from exc
    if first > last or first.year < 1990 or last.year > date.today().year + 1:
        raise ValueError("日期范围无效")
    path = max(ARCHIVE.glob("date=*/ths.zip"), default=None)
    if path is None:
        raise FileNotFoundError("同花顺板块成分快照缺失")
    try:
        memberships = _membership(path, path.stat().st_mtime_ns, prefix).get(stock, {})
    except (BadZipFile, csv.Error, UnicodeError) as exc:
        raise OSError("同花顺板块成分快照无法读取") from exc
    items = []
    for code, name in sorted(memberships.items()):
        points = {}
        missing_years = []
        for year in range(first.year, last.year + 1):
            refresh = int(time.time()) // 60 if year >= date.today().year else 0
            try:
                closes = _year_closes(code, interval, year, refresh)
            except (OSError, ValueError, KeyError):
                missing_years.append(year)
                continue
            points.update((stamp, value) for stamp, value in closes.items() if start <= stamp[:8] <= end)
        items.append({"code": code, "name": name, "closes": points, "failedYears": missing_years})
    return {"items": items, "asOf": path.parent.name.removeprefix("date=")}
