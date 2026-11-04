from datetime import date, timedelta
from http import HTTPStatus

import pandas as pd
import pytest

import api_server
import market_ep_service as service
from market_data_service import MarketDataNotFoundError, MarketDataValidationError


def _write_frame(path, days, *, latest_yield=0.05):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "time": pd.to_datetime(days),
            "daily_count": [100] * len(days),
            "valid_count": [95] * len(days),
            "loss_count": [20] * len(days),
            "earnings_yield_including_losses": [0.04] * (len(days) - 1) + [latest_yield],
            "profit_cap_coverage": [0.95] * len(days),
            "daily_stock_coverage": [0.98] * len(days),
        }
    ).to_parquet(path, index=False)


@pytest.fixture
def market_ep_fixture(tmp_path, monkeypatch):
    path = tmp_path / "market_pe_daily.parquet"
    latest_day = date.today()
    _write_frame(path, ["2011-12-30", latest_day - timedelta(days=1), latest_day])
    monkeypatch.setattr(service, "_resolve_data_path", lambda: path)
    service.clear_market_ep_cache()
    yield path, latest_day
    service.clear_market_ep_cache()


def test_query_returns_recent_market_ep_and_filters_preheat(market_ep_fixture):
    _, latest_day = market_ep_fixture
    payload = service.query_market_ep(points="1", today=latest_day)

    assert payload["status"]["ok"] is True
    assert payload["status"]["latest_date"] == latest_day.isoformat()
    assert payload["meta"]["returned_points"] == 1
    assert payload["points"][0]["date"] == latest_day.isoformat()
    assert payload["points"][0]["ep_including_losses"] == pytest.approx(0.05)
    assert "ep_positive_only" not in payload["points"][0]
    assert payload["points"][0]["profit_cap_coverage"] == pytest.approx(0.95)


def test_stale_data_is_returned_but_marked_unhealthy(tmp_path, monkeypatch):
    path = tmp_path / "market_pe_daily.parquet"
    latest_day = date.today() - timedelta(days=service.MAX_STALE_DAYS + 1)
    _write_frame(path, [latest_day - timedelta(days=1), latest_day])
    monkeypatch.setattr(service, "_resolve_data_path", lambda: path)
    service.clear_market_ep_cache()

    payload = service.query_market_ep(today=date.today())

    assert payload["points"]
    assert payload["status"]["ok"] is False
    assert payload["status"]["code"] == "stale"
    assert "延迟" in payload["status"]["message"]


@pytest.mark.parametrize("points", [0, service.MAX_POINTS + 1, "bad"])
def test_rejects_invalid_point_count(points, market_ep_fixture):
    with pytest.raises(MarketDataValidationError, match="points"):
        service.query_market_ep(points)


def test_missing_local_data_raises_not_found(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_resolve_data_path", lambda: tmp_path / "missing.parquet")
    service.clear_market_ep_cache()

    with pytest.raises(MarketDataNotFoundError, match="数据文件不存在"):
        service.query_market_ep()


class _DummyHandler:
    def __init__(self):
        self.sent = None

    def _first_query_value(self, query, key):
        return query.get(key, [None])[0]

    def _send_json(self, status, payload):
        self.sent = (status, payload)


def test_api_handler_forwards_market_ep_options(monkeypatch):
    calls = {}

    def fake_query(points, *, refresh=False):
        calls.update({"points": points, "refresh": refresh})
        return {"points": []}

    monkeypatch.setattr(api_server, "query_market_ep", fake_query)
    handler = _DummyHandler()
    api_server.ApiRequestHandler._handle_market_ep(handler, {"points": ["400"], "refresh": ["true"]})

    assert handler.sent == (HTTPStatus.OK, {"points": []})
    assert calls == {"points": "400", "refresh": True}
