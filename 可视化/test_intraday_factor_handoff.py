"""盘中末值与正式日频数据逐日期、逐因子的交接回归。"""
import json
import sqlite3
from datetime import datetime, timezone

import pandas as pd
import pytest

import market_data_service as service


CODE = "000001.SZ"
BUY = "total_buy_signal"
SELL = "sell_factor_1_5_120"


def stamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


@pytest.fixture
def roots(tmp_path, monkeypatch):
    formal, live, legacy = [tmp_path / x for x in ("formal", "live", "legacy")]
    formal.mkdir()
    monkeypatch.setattr(service, "SIGNAL_DAILY_BASE_PATH", str(formal))
    monkeypatch.setattr(service, "SIGNAL_DAILY_LABEL_BASE_PATH", str(tmp_path / "labels"))
    monkeypatch.setattr(service, "WEB_FACTOR_SNAPSHOT_BASE_PATH", str(live))
    monkeypatch.setattr(service, "INTRADAY_SIGNAL_SNAPSHOT_BASE_PATH", str(legacy))
    monkeypatch.setattr(service, "_current_intraday_day_ts", lambda: stamp("2026-11-09"))
    monkeypatch.setattr(service, "_get_sector_model_factor_map", lambda **kw: {})
    monkeypatch.setattr(service, "_load_factor_catalog", lambda *a, **kw: {
        "core_factors": [BUY, SELL], "groups": [{"group_id": "buy", "children": [BUY]}]})
    return formal, live, legacy


def formal(root, factor, days, values):
    path = root / f"factor={factor}" / "year=2026/month=11/merged.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"htsc_code": [CODE] * len(days), "time": pd.to_datetime(days), "value": values}).to_parquet(path, index=False)


def live(root, day, values, *, meta_day=None, quote_day=None):
    root.mkdir(exist_ok=True)
    path = root / f"factor_snapshot_{day}.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE snapshot_meta(id INTEGER PRIMARY KEY,trading_day TEXT,round_id INTEGER,quote_cutoff_time TEXT);"
                           "CREATE TABLE stock_snapshots(htsc_code TEXT PRIMARY KEY,quote_at TEXT,factors_json TEXT);")
        quote_at = (quote_day or day) + " 15:00:02"
        conn.execute("INSERT INTO snapshot_meta VALUES(1,?,1,?)", (meta_day or day, quote_at))
        conn.execute("INSERT INTO stock_snapshots VALUES(?,?,?)", (CODE, quote_at, json.dumps(values)))
    return path


def snapshot(day, **kw):
    return service.query_market_factor_snapshot(CODE, "1day", stamp(day), **kw)


def signal(start, end, **kw):
    return service.query_market_signal(CODE, "1day", BUY, stamp(start), stamp(end), **kw)


def test_formal_zero_replaces_intraday_one_per_factor(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [1.0])
    formal(disk, SELL, ["2026-11-06"], [0.0])
    live(cache, "2026-11-09", {BUY: 1.0, SELL: 1.0})
    first = snapshot("2026-11-09")
    assert first["factors"] == {BUY: 1.0, SELL: 1.0}
    assert first["meta"]["source"] == "intraday_snapshot"
    formal(disk, BUY, ["2026-11-06", "2026-11-09"], [1.0, 0.0])
    mixed = snapshot("2026-11-09")
    assert mixed["factors"] == {BUY: 0.0, SELL: 1.0}
    assert mixed["meta"]["factor_sources"] == {BUY: "formal", SELL: "intraday"}
    assert mixed["meta"]["source"] == "formal_with_intraday"
    formal(disk, SELL, ["2026-11-06", "2026-11-09"], [0.0, 0.0])
    final = snapshot("2026-11-09")
    assert final["factors"] == {BUY: 0.0, SELL: 0.0}
    assert final["meta"]["provisional"] is False
    assert signal("2026-11-06", "2026-11-10")["signals"][-1] == {"time": stamp("2026-11-09"), "value": 0.0}


def test_only_current_day_snapshot_merges_and_respects_range_limit(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-02", "2026-11-06"], [0.0, 0.0])
    old = live(cache, "2026-11-05", {BUY: 1.0})
    live(cache, "2026-11-06", {BUY: 1.0})
    live(cache, "2026-11-09", {BUY: 1.0})
    archived = old.read_bytes()
    result = signal("2026-11-02", "2026-11-10", limit=2)
    assert result["signals"] == [{"time": stamp("2026-11-06"), "value": 0.0}, {"time": stamp("2026-11-09"), "value": 1.0}]
    assert snapshot("2026-11-06")["factors"][BUY] == 0.0
    assert signal("2026-11-05", "2026-11-06")["signals"] == [{"time": stamp("2026-11-06"), "value": 0.0}]
    assert snapshot("2026-11-05")["factors"][BUY] is None
    assert old.read_bytes() == archived


def test_stale_snapshot_is_never_relabelled_today(roots):
    disk, cache, legacy = roots
    formal(disk, BUY, ["2026-11-06"], [1.0])
    formal(disk, SELL, ["2026-11-06"], [0.0])
    live(cache, "2026-11-05", {BUY: 1.0})
    legacy.mkdir()
    (legacy / "intraday_signal_snapshot_2026-07-17.sqlite").touch()
    result = snapshot("2026-11-09")
    assert result["factors"] == {BUY: None, SELL: None}
    assert set(result["meta"]["missing_factors"]) == {BUY, SELL}
    assert service._intraday_snapshot_path_for_timestamp(stamp("2026-11-09")) is None


@pytest.mark.parametrize("kwargs", [{"meta_day": "2026-11-05"}, {"quote_day": "2026-11-05"}])
def test_mismatched_snapshot_date_is_rejected(roots, kwargs):
    live(roots[1], "2026-11-09", {BUY: 1.0}, **kwargs)
    assert service._query_intraday_factor_snapshot_fallback(CODE, stamp("2026-11-09")) is None


def test_group_filter_and_unavailable_value_remain_missing(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [0.0])
    formal(disk, SELL, ["2026-11-06"], [0.0])
    live(cache, "2026-11-09", {BUY: None, SELL: 1.0})
    result = snapshot("2026-11-09", mode="group", group_id="buy")
    assert result["factors"] == {BUY: None}
    assert result["meta"]["mode"] == "group"
    assert result["meta"]["group_id"] == "buy"
    assert signal("2026-11-06", "2026-11-10")["signals"][-1]["value"] is None


def test_formal_null_is_authoritative_too(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-09"], [None])
    live(cache, "2026-11-09", {BUY: 1.0})
    result = snapshot("2026-11-09")
    assert result["factors"][BUY] is None
    assert signal("2026-11-09", "2026-11-09")["signals"] == [
        {"time": stamp("2026-11-09"), "value": None}]
    assert result["meta"]["factor_sources"][BUY] == "formal"


def test_formal_curve_missing_and_nonfinite_are_not_zero(roots):
    disk, _, _ = roots
    days = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]
    formal(disk, BUY, days, [None, 0., 2., float("inf"), float("nan")])
    actual = signal(days[0], days[-1])["signals"]
    assert actual == [{"time": stamp(day), "value": value}
                      for day, value in zip(days, [None, 0., 2., None, None])]


def release_with_versions(disk, path, versions):
    release = disk / "_state/factor_formula_release.json"
    release.parent.mkdir(parents=True, exist_ok=True)
    release.write_text(json.dumps({"formula_version": "new-version", "activated_at": "2026-11-09 09:00:00"}), encoding="utf-8")
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE stock_snapshots ADD COLUMN factor_meta_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute("UPDATE stock_snapshots SET factor_meta_json=?", (json.dumps({name: {"formula_version": version} for name, version in versions.items()}),))


@pytest.mark.parametrize("versions", [{}, {BUY: "old-version"}])
def test_release_marks_legacy_snapshot_missing_without_changing_evidence(roots, versions):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [0.0])
    path = live(cache, "2026-11-09", {BUY: 1.0})
    release_with_versions(disk, path, versions)
    before = path.read_bytes()
    assert service._query_intraday_factor_snapshot_fallback(CODE, stamp("2026-11-09")) is None
    assert snapshot("2026-11-09")["factors"][BUY] is None
    assert path.read_bytes() == before


def test_release_accepts_matching_factor_and_preserves_missing_value(roots):
    disk, cache, _ = roots
    path = live(cache, "2026-11-09", {BUY: None, SELL: 1.0})
    release_with_versions(disk, path, {BUY: "new-version", SELL: "old-version"})
    result = service._query_intraday_factor_snapshot_fallback(CODE, stamp("2026-11-09"))
    assert result["factors"] == {BUY: None}


def test_chronological_curve_query_keeps_raw_null(roots):
    import duckdb
    disk, _, _ = roots
    formal(disk, BUY, ["2026-11-02", "2026-11-03"], [None, 0.])
    path = next((disk / f"factor={BUY}").glob("year=*/month=*/merged.parquet"))
    with duckdb.connect() as con:
        rows = con.execute(service._build_signal_sql_chronological_limited(1, 10),
                           [str(path), CODE, stamp("2026-11-02"), stamp("2026-11-03")]).fetchall()
    assert rows == [(stamp("2026-11-02"), None), (stamp("2026-11-03"), 0.)]


def test_complete_formal_day_does_not_read_broken_intraday_file(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-09"], [0.0])
    formal(disk, SELL, ["2026-11-09"], [1.0])
    cache.mkdir()
    (cache / "factor_snapshot_2026-11-09.sqlite").write_bytes(b"invalid sqlite")
    assert snapshot("2026-11-09")["factors"] == {BUY: 0.0, SELL: 1.0}
    assert signal("2026-11-09", "2026-11-10")["signals"] == [{"time": stamp("2026-11-09"), "value": 0.0}]


def test_absent_sector_probability_is_not_a_formal_zero(roots, monkeypatch, tmp_path):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [0.0])
    live(cache, "2026-11-09", {BUY: 1.0})
    path = tmp_path / "probability.parquet"
    pd.DataFrame({"htsc_code": ["881001.THS"], "time": pd.to_datetime(["2026-11-06"]),
                  "5d_prob_peak_bearish": [0.2]}).to_parquet(path, index=False)
    monkeypatch.setattr(service, "_get_sector_model_factor_map", lambda **kw: {"5d_prob_peak_bearish": str(path)})
    result = snapshot("2026-11-09", mode="all")
    assert result["factors"]["5d_prob_peak_bearish"] is None
    assert result["meta"]["factor_sources"]["5d_prob_peak_bearish"] == "missing"
    assert result["meta"]["source"] == "intraday_snapshot"


def test_coupling_reads_same_intraday_then_formal_values(roots):
    disk, cache, _ = roots
    formal(disk, "mac_total", ["2026-11-06"], [3.0])
    formal(disk, "bottom_fishing_score", ["2026-11-06"], [2.0])
    live(cache, "2026-11-09", {"mac_total": 3.0, "bottom_fishing_score": 2.0})
    names = ["mac_total", "bottom_fishing_score"]
    result = service.query_market_factor_couple_series(CODE, "1day", names)
    assert result["series"][-1] == {"time": stamp("2026-11-09"), "value": 1.0}
    formal(disk, "mac_total", ["2026-11-06", "2026-11-09"], [3.0, 0.0])
    result = service.query_market_factor_couple_series(CODE, "1day", names)
    assert result["series"][-1] == {"time": stamp("2026-11-09"), "value": 0.0}


def test_retained_factors_keep_individual_times_and_formal_precedence(roots):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [0.0])
    formal(disk, SELL, ["2026-11-06"], [0.0])
    path = live(cache, "2026-11-09", {BUY: 0.0, SELL: 1.0})
    times = {BUY: {"quote_at": "2026-11-09 14:00:00", "calculated_at": "2026-11-09 14:00:01"},
             SELL: {"quote_at": "2026-11-09 10:00:00", "calculated_at": "2026-11-09 10:00:02"}}
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE stock_snapshots ADD COLUMN factor_meta_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute("UPDATE stock_snapshots SET factor_meta_json=?", (json.dumps(times),))
    result = snapshot("2026-11-09")
    assert result["meta"]["factor_quote_times"][SELL] == times[SELL]["quote_at"]
    assert result["meta"]["factor_calculated_times"][SELL] == times[SELL]["calculated_at"]
    assert result["meta"]["quote_start_time"] == times[SELL]["quote_at"]
    assert result["meta"]["quote_cutoff_time"] == times[BUY]["quote_at"]
    series = service.query_market_signal(CODE, "1day", SELL, stamp("2026-11-09"), stamp("2026-11-09"))
    assert series["meta"]["quote_cutoff_time"] == times[SELL]["quote_at"]
    formal(disk, SELL, ["2026-11-09"], [0.0])
    result = snapshot("2026-11-09")
    assert result["factors"][SELL] == 0.0
    assert result["meta"]["factor_sources"][SELL] == "formal"
    assert SELL not in result["meta"]["factor_quote_times"]


def test_next_day_disables_intraday_values_but_keeps_files(roots, monkeypatch):
    disk, cache, _ = roots
    formal(disk, BUY, ["2026-11-06"], [0.0])
    path = live(cache, "2026-11-09", {BUY: 1.0})
    archive = path.read_bytes()
    assert snapshot("2026-11-09")["factors"][BUY] == 1.0
    monkeypatch.setattr(service, "_current_intraday_day_ts", lambda: stamp("2026-11-10"))
    assert snapshot("2026-11-09")["factors"][BUY] is None
    assert not snapshot("2026-11-09")["meta"]["provisional"]
    assert signal("2026-11-06", "2026-11-10")["signals"] == [{"time": stamp("2026-11-06"), "value": 0.0}]
    assert path.read_bytes() == archive
    formal(disk, BUY, ["2026-11-06", "2026-11-09"], [0.0, 0.0])
    assert snapshot("2026-11-09")["factors"][BUY] == 0.0
    assert path.read_bytes() == archive


def test_coupling_excludes_archived_intraday_dates(roots):
    disk, cache, _ = roots
    names = ["mac_total", "bottom_fishing_score"]
    for name in names:
        formal(disk, name, ["2026-11-06"], [2.0])
    live(cache, "2026-11-05", {name: 3.0 for name in names})
    live(cache, "2026-11-09", {name: 3.0 for name in names})
    series = service.query_market_factor_couple_series(CODE, "1day", names)["series"]
    assert [row["time"] for row in series] == [stamp("2026-11-06"), stamp("2026-11-09")]


@pytest.mark.parametrize("utc_time,day", [
    ("2026-11-09T15:59:59+00:00", "2026-11-09"),
    ("2026-11-09T16:00:00+00:00", "2026-11-10"),
])
def test_day_boundary_uses_beijing_midnight(monkeypatch, utc_time, day):
    moment = datetime.fromisoformat(utc_time)
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
    monkeypatch.setattr(service, "datetime", FixedDatetime)
    assert service._current_intraday_day_ts() == stamp(day)
