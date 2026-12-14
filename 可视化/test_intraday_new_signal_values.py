"""新增股票：昨日正式收盘与今日实时/收盘的所选信号股票池差集。"""
import json
import sqlite3
from datetime import datetime, timezone, timedelta

import pandas as pd
import pytest

import market_data_service as service


BUY = "total_buy_signal"
TDX = "tdx_five_day_level6_no_concentration"
A, B, C = "000568.SZ", "000089.SZ", "001227.SZ"


@pytest.fixture
def roots(tmp_path, monkeypatch):
    formal, live = tmp_path / "formal", tmp_path / "live"
    formal.mkdir()
    live.mkdir()
    monkeypatch.setattr(service, "SIGNAL_DAILY_BASE_PATH", str(formal))
    monkeypatch.setattr(service, "SIGNAL_DAILY_LABEL_BASE_PATH", str(tmp_path / "labels"))
    monkeypatch.setattr(service, "WEB_FACTOR_SNAPSHOT_BASE_PATH", str(live))
    monkeypatch.setattr(service, "_load_stock_universe_records", lambda: [{"code":A,"name":"泸州老窖"}])
    monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026, 11, 12, 10, 12, tzinfo=timezone(timedelta(hours=8))))
    service._NEW_SIGNAL_FORMAL_CACHE.clear()
    return formal, live


def write_formal(root, factor, values):
    path = root / f"factor={factor}/year=2026/month=11/merged.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"htsc_code": code, "time": pd.Timestamp(day), "value": value}
                  for day, code, value in values]).to_parquet(path, index=False)


def write_live(root, values, quote_at="2026-11-12 10:11:45", *, old_factors=()):
    finished = "2026-11-12 10:12:35.307505" if quote_at[11:] < "15:00:00" else "2026-11-12 15:01:00"
    with sqlite3.connect(root / "factor_snapshot_2026-11-12.sqlite") as conn:
        conn.executescript("CREATE TABLE snapshot_meta(id INTEGER PRIMARY KEY,trading_day TEXT,round_id INTEGER,quote_cutoff_time TEXT,calc_finished_at TEXT);"
                           "CREATE TABLE stock_snapshots(htsc_code TEXT PRIMARY KEY,quote_at TEXT,factors_json TEXT,factor_meta_json TEXT);")
        conn.execute("INSERT INTO snapshot_meta VALUES(1,'2026-11-12',42,?,?)", (quote_at, finished))
        for code, factors in values.items():
            meta = {factor: {"quote_at":quote_at,"calculated_at": "2026-11-12 09:30:00" if factor in old_factors else finished}
                    for factor in factors}
            conn.execute("INSERT INTO stock_snapshots VALUES(?,?,?,?)", (code,quote_at,json.dumps(factors),json.dumps(meta)))


def compare(factors=TDX):
    return service.query_intraday_new_signals("2026-11-12", "2026-11-11", factors)


def test_luzhou_old_hit_is_not_current_but_current_buy_is_new(roots):
    formal, live = roots
    for factor in (BUY, TDX):
        write_formal(formal, factor, [("2026-11-11", A, 0)])
    write_live(live, {A:{BUY:1,TDX:0}})
    assert compare()["stocks"] == []
    row = compare(BUY)["stocks"][0]
    assert row["htsc_code"] == A
    assert row["stock_name"] == "泸州老窖"
    assert [s["key"] for s in row["signals"]] == [BUY]
    assert compare(BUY)["meta"]["mode"] == "realtime"


def test_both_days_use_same_or_selection_and_stock_level_difference(roots):
    formal, live = roots
    write_formal(formal, BUY, [("2026-11-11",A,0),("2026-11-11",B,1)])
    write_formal(formal, TDX, [("2026-11-11",A,1),("2026-11-11",B,0)])
    write_live(live, {A:{BUY:1,TDX:0},B:{BUY:1,TDX:1}})
    assert [r["htsc_code"] for r in compare(BUY)["stocks"]] == [A]
    assert [r["htsc_code"] for r in compare(TDX)["stocks"]] == [B]
    assert compare(f"{BUY},{TDX}")["stocks"] == []


def test_missing_previous_value_never_means_zero_and_valid_zero_is_allowed(roots):
    formal, live = roots
    write_formal(formal, TDX, [("2026-11-11",A,None),("2026-11-11",B,0)])
    write_live(live, {A:{TDX:1},B:{TDX:1},C:{TDX:1}})
    result = compare()
    assert [r["htsc_code"] for r in result["stocks"]] == [B]
    assert result["meta"]["unknown_previous_count"] == 2


def test_missing_previous_day_fails_instead_of_all_new(roots):
    write_formal(roots[0], TDX, [("2026-11-10",A,0)])
    write_live(roots[1], {A:{TDX:1}})
    with pytest.raises(service.MarketDataNotFoundError, match="正式收盘数据"):
        compare()


def test_old_disabled_factor_is_not_current_and_null_is_not_zero(roots):
    for factor in (BUY,TDX):
        write_formal(roots[0], factor, [("2026-11-11",A,0)])
    write_live(roots[1], {A:{BUY:1,TDX:1}}, old_factors=(TDX,))
    result = compare(f"{BUY},{TDX}")
    assert [s["key"] for s in result["stocks"][0]["signals"]] == [BUY]
    assert result["meta"]["unavailable_current_signals"] == [TDX]
    with pytest.raises(service.MarketDataNotFoundError, match="尚未计算"):
        compare()


def test_after_close_rejects_preclose_snapshot(roots, monkeypatch):
    write_formal(roots[0], TDX, [("2026-11-11",A,0)])
    write_live(roots[1], {A:{TDX:1}}, quote_at="2026-11-12 14:59:59")
    monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026,11,12,15,1))
    with pytest.raises(service.MarketDataNotFoundError, match="收盘结果尚未就绪"):
        compare()


def test_close_snapshot_then_formal_zero_or_null_replaces_it(roots, monkeypatch):
    formal, live = roots
    write_formal(formal, TDX, [("2026-11-11",A,0),("2026-11-11",B,0)])
    write_live(live, {A:{TDX:1},B:{TDX:0}}, quote_at="2026-11-12 15:00:00")
    monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026,11,12,15,5))
    first = compare()
    assert first["meta"]["mode"] == "close"
    assert first["stocks"][0]["signals"][0]["source"] == "intraday_close"
    for value in (0, None):
        write_formal(formal, TDX, [("2026-11-11",A,0),("2026-11-11",B,0),
                                  ("2026-11-12",A,value),("2026-11-12",B,0)])
        assert compare()["stocks"] == []


def test_historical_view_uses_formal_close_and_ignores_old_intraday(roots, monkeypatch):
    write_formal(roots[0], TDX, [("2026-11-11",A,0),("2026-11-12",A,0)])
    write_live(roots[1], {A:{TDX:1}})
    monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026,11,13,10))
    assert compare()["stocks"] == []


@pytest.mark.parametrize("args", [
    ("2026-11-12","2026-11-12",TDX), ("2026-11-13","2026-11-11",TDX),
    ("2026-02-30","2026-02-27",TDX), ("2026-11-12","2026-11-11","../bad"),
    ("2026-11-12","2026-11-11",""),
])
def test_validation(roots,args):
    with pytest.raises(service.MarketDataValidationError):
        service.query_intraday_new_signals(*args)


def test_read_only_handler_forwards_selection_and_errors(monkeypatch):
    import api_server
    class Handler:
        def _first_query_value(self,query,key): return query.get(key,[None])[0]
        def _send_json(self,status,payload): self.sent=(int(status),payload)
    handler=Handler()
    calls=[]
    monkeypatch.setattr(api_server,"query_intraday_new_signals",lambda **kw: calls.append(kw) or {"stocks":[]})
    api_server.ApiRequestHandler._handle_intraday_new_signals(handler,{"day":["2026-11-12"],"baseline_day":["2026-11-11"],"signals":[TDX]})
    assert handler.sent==(200,{"stocks":[]})
    assert calls==[{"day":"2026-11-12","baseline_day":"2026-11-11","signals":TDX}]
    for error,status in [(service.MarketDataValidationError,400),(service.MarketDataNotFoundError,404),(service.MarketDataError,500)]:
        def fail(**kw): raise error("数据缺失")
        monkeypatch.setattr(api_server,"query_intraday_new_signals",fail)
        api_server.ApiRequestHandler._handle_intraday_new_signals(handler,{})
        assert handler.sent[0]==status


def test_real_http_route_returns_current_values_and_cors(roots):
    import threading
    import urllib.request
    import api_server
    write_formal(roots[0], TDX, [("2026-11-11",A,0)])
    write_live(roots[1], {A:{TDX:1}})
    with api_server.ReuseThreadingHTTPServer(("127.0.0.1",0), api_server.ApiRequestHandler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}/api/market/intraday-new-signals?day=2026-11-12&baseline_day=2026-11-11&signals={TDX}"
            with urllib.request.urlopen(url,timeout=5) as response:
                data=json.load(response)
                assert response.status==200
                assert response.headers.get("Access-Control-Allow-Origin")
                assert data["stocks"][0]["htsc_code"]==A
        finally:
            server.shutdown()
            thread.join(timeout=5)


def released_versions(formal_root, live_root, versions):
    release = formal_root / "_state/factor_formula_release.json"
    release.parent.mkdir(parents=True, exist_ok=True)
    release.write_text(json.dumps({"formula_version": "new-version", "activated_at": "2026-11-12 09:00:00"}), encoding="utf-8")
    with sqlite3.connect(live_root / "factor_snapshot_2026-11-12.sqlite") as conn:
        rows = conn.execute("SELECT htsc_code,factor_meta_json FROM stock_snapshots").fetchall()
        for code, raw in rows:
            metadata = json.loads(raw)
            for factor, version in versions.items():
                if factor in metadata and version is not None:
                    metadata[factor]["formula_version"] = version
            conn.execute("UPDATE stock_snapshots SET factor_meta_json=? WHERE htsc_code=?", (json.dumps(metadata), code))


@pytest.mark.parametrize("version", [None, "old-version"])
@pytest.mark.parametrize("closed", [False, True])
def test_release_never_compares_old_snapshot_against_new_baseline(roots, monkeypatch, version, closed):
    disk, cache = roots
    write_formal(disk, BUY, [("2026-11-11", A, 0)])
    write_live(cache, {A: {BUY: 1}}, quote_at="2026-11-12 15:00:00" if closed else "2026-11-12 10:11:45")
    released_versions(disk, cache, {BUY: version})
    before = (cache / "factor_snapshot_2026-11-12.sqlite").read_bytes()
    if closed:
        monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026, 11, 12, 15, 5))
    with pytest.raises(service.MarketDataNotFoundError):
        compare(BUY)
    assert (cache / "factor_snapshot_2026-11-12.sqlite").read_bytes() == before


def test_release_accepts_matching_version_and_filters_each_factor(roots):
    disk, cache = roots
    for factor in (BUY, TDX):
        write_formal(disk, factor, [("2026-11-11", A, 0)])
    write_live(cache, {A: {BUY: 1, TDX: 1}})
    released_versions(disk, cache, {BUY: "new-version", TDX: "old-version"})
    result = compare(f"{BUY},{TDX}")
    assert [item["key"] for item in result["stocks"][0]["signals"]] == [BUY]
    assert result["meta"]["unavailable_current_signals"] == [TDX]


def test_release_keeps_formal_close_priority_over_legacy_snapshot(roots, monkeypatch):
    disk, cache = roots
    write_formal(disk, BUY, [("2026-11-11", A, 0), ("2026-11-12", A, 0)])
    write_live(cache, {A: {BUY: 1}}, quote_at="2026-11-12 15:00:00")
    released_versions(disk, cache, {BUY: "old-version"})
    monkeypatch.setattr(service, "_new_signal_now", lambda: datetime(2026, 11, 12, 15, 5))
    assert compare(BUY)["stocks"] == []
