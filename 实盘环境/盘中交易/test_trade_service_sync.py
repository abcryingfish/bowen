# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from trade_service import TradeEngine


class _Store:
    def __init__(self):
        self.positions = [{"stock_code": "000001.SZ", "shares": 100}]
        self.mutations = []

    def update_account_cash(self, account_id, cash):
        self.mutations.append(("cash", account_id, cash))

    def list_positions(self):
        return self.positions

    def upsert_position(self, stock_code, shares, avg_cost, today_buy=0):
        self.mutations.append(("position", stock_code, shares, avg_cost, today_buy))


def test_empty_broker_read_does_not_clear_local_positions(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "gui_trader",
        SimpleNamespace(get_asset=lambda: {
            "total_asset": None,
            "available": None,
            "cash": None,
            "positions": [],
        }),
    )
    store = _Store()

    result = TradeEngine(store).sync_broker_account()

    assert result["ok"] is False
    assert store.mutations == []
    assert store.positions == [{"stock_code": "000001.SZ", "shares": 100}]
