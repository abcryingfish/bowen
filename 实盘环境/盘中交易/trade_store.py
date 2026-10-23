# -*- coding: utf-8 -*-
"""盘中交易存储：规则 / 触发 / 聊天流，SQLite 单文件。

数据库：D:/database/intraday_trade/trade.db
表：
  rules       —— 解析后的交易规则（含 raw_text 原始指令 + rule_json 结构化规则）
  alerts      —— 规则触发的待确认项（pending/confirmed/ignored）
  chat_events —— QQ 聊天式时间线（system=触发 / user=确认 / order=成交回报）
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

DB_PATH = Path(r"D:\database\intraday_trade\trade.db")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


class TradeStore:
    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._init_schema()
        self._migrate()

    def _migrate(self) -> None:
        """给旧库补齐后加的列（SQLite 不会自动给已存在的表加列）。"""
        with self._lock:
            pos_cols = [r["name"] for r in self._con.execute("PRAGMA table_info(positions)").fetchall()]
            if "today_buy" not in pos_cols:
                self._con.execute("ALTER TABLE positions ADD COLUMN today_buy INTEGER DEFAULT 0")
            if "trade_date" not in pos_cols:
                self._con.execute("ALTER TABLE positions ADD COLUMN trade_date TEXT")
            trade_cols = [r["name"] for r in self._con.execute("PRAGMA table_info(trades)").fetchall()]
            if "source" not in trade_cols:
                self._con.execute("ALTER TABLE trades ADD COLUMN source TEXT DEFAULT 'simulated'")
            self._con.commit()

    def _init_schema(self) -> None:
        with self._lock:
            self._con.executescript(
                """
                CREATE TABLE IF NOT EXISTS rules (
                    id TEXT PRIMARY KEY,
                    raw_text TEXT NOT NULL,
                    rule_json TEXT NOT NULL,
                    stock_code TEXT,
                    stock_name TEXT,
                    action TEXT,
                    position TEXT,
                    status TEXT DEFAULT 'enabled',
                    valid_days INTEGER DEFAULT 1,
                    execution_mode TEXT DEFAULT 'review',
                    triggered_day TEXT,
                    created_at TEXT,
                    updated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS alerts (
                    id TEXT PRIMARY KEY,
                    rule_id TEXT,
                    stock_code TEXT,
                    stock_name TEXT,
                    last_price REAL,
                    change_pct REAL,
                    message TEXT,
                    action TEXT,
                    position TEXT,
                    status TEXT DEFAULT 'pending',
                    created_at TEXT,
                    resolved_at TEXT
                );
                CREATE TABLE IF NOT EXISTS chat_events (
                    id TEXT PRIMARY KEY,
                    type TEXT,
                    content TEXT,
                    raw_text TEXT,
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS trades (
                    id TEXT PRIMARY KEY,
                    stock_code TEXT,
                    side TEXT,
                    shares INTEGER,
                    price REAL,
                    amount REAL,
                    simulated INTEGER DEFAULT 1,
                    source TEXT DEFAULT 'simulated',
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS positions (
                    stock_code TEXT PRIMARY KEY,
                    shares INTEGER,
                    avg_cost REAL,
                    today_buy INTEGER DEFAULT 0,
                    trade_date TEXT,
                    updated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS account (
                    account_id TEXT PRIMARY KEY,
                    broker TEXT,
                    initial_cash REAL,
                    cash REAL,
                    updated_at TEXT
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    broker_order_id TEXT,
                    account_id TEXT,
                    stock_code TEXT,
                    side TEXT,
                    shares INTEGER,
                    filled_shares INTEGER DEFAULT 0,
                    price REAL,
                    avg_fill_price REAL,
                    status TEXT DEFAULT 'submitted',
                    submitted_at TEXT,
                    filled_at TEXT,
                    cancelled_at TEXT,
                    remark TEXT
                );
                CREATE TABLE IF NOT EXISTS ledger (
                    id TEXT PRIMARY KEY,
                    account_id TEXT,
                    type TEXT,
                    stock_code TEXT,
                    shares INTEGER,
                    cash_delta REAL,
                    cash_after REAL,
                    order_id TEXT,
                    created_at TEXT
                );
                """
            )
            self._con.commit()

    # ---- 规则 ----
    def add_rule(self, raw_text: str, rule: dict[str, Any]) -> str:
        rid = uuid.uuid4().hex[:12]
        now = _now()
        with self._lock:
            self._con.execute(
                "INSERT INTO rules (id, raw_text, rule_json, stock_code, stock_name, action, position,"
                " status, valid_days, execution_mode, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid, raw_text, json.dumps(rule, ensure_ascii=False),
                    rule.get("stock_code"), rule.get("stock"),
                    rule.get("action"),
                    self._position_text(rule),
                    "enabled", int(rule.get("valid_days", 1)),
                    rule.get("execution_mode", "review"), now, now,
                ),
            )
            self._con.commit()
        return rid

    @staticmethod
    def _position_text(rule: dict[str, Any]) -> str:
        for f in ("position_pct", "amount", "shares"):
            if f in rule and rule[f] is not None:
                return f"{rule[f]}{'%' if f == 'position_pct' else ''}"
        return ""

    def list_rules(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._con.execute(
                    "SELECT * FROM rules WHERE status=? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = self._con.execute("SELECT * FROM rules ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["rule"] = json.loads(d.pop("rule_json"))
            out.append(d)
        return out

    def get_rule(self, rid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM rules WHERE id=?", (rid,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["rule"] = json.loads(d.pop("rule_json"))
        return d

    def set_rule_status(self, rid: str, status: str) -> bool:
        with self._lock:
            cur = self._con.execute(
                "UPDATE rules SET status=?, updated_at=? WHERE id=? AND status!='done'",
                (status, _now(), rid),
            )
            self._con.commit()
            return cur.rowcount > 0

    def delete_rule(self, rid: str) -> bool:
        with self._lock:
            cur = self._con.execute("DELETE FROM rules WHERE id=?", (rid,))
            self._con.commit()
            return cur.rowcount > 0

    def mark_rule_triggered(self, rid: str) -> None:
        with self._lock:
            self._con.execute(
                "UPDATE rules SET triggered_day=?, updated_at=? WHERE id=?",
                (_today(), _now(), rid),
            )
            self._con.commit()

    def get_triggered_day(self, rid: str) -> str | None:
        with self._lock:
            row = self._con.execute("SELECT triggered_day FROM rules WHERE id=?", (rid,)).fetchone()
        return row["triggered_day"] if row else None

    # ---- 触发 / 聊天 ----
    def add_alert(self, rule: dict[str, Any], snapshot: dict[str, Any]) -> str:
        aid = uuid.uuid4().hex[:12]
        message = self._alert_message(rule, snapshot)
        with self._lock:
            self._con.execute(
                "INSERT INTO alerts (id, rule_id, stock_code, stock_name, last_price, change_pct,"
                " message, action, position, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    aid, rule.get("id"), rule.get("stock_code"), rule.get("stock_name") or rule.get("stock"),
                    snapshot.get("last_price"), snapshot.get("change_pct"),
                    message, rule.get("action"), rule.get("position"), "pending", _now(),
                ),
            )
            self._con.commit()
        self.add_chat("system", message, raw_text=rule.get("raw_text"))
        return aid

    @staticmethod
    def _alert_message(rule: dict[str, Any], snapshot: dict[str, Any]) -> str:
        name = rule.get("stock_name") or rule.get("stock_code")
        action_cn = {"buy": "买入", "sell": "卖出", "add": "加仓", "reduce": "减仓", "clear": "清仓"}
        act = action_cn.get(rule.get("action"), rule.get("action"))
        parts = []
        if snapshot.get("change_pct") is not None:
            parts.append(f"现涨幅 {snapshot['change_pct']:.2f}%")
        if snapshot.get("position_pnl_pct") is not None:
            parts.append(f"浮盈亏 {snapshot['position_pnl_pct']:.2f}%")
        pct_txt = "，".join(parts)
        pos = rule.get("position") or ""
        return f"{name} {pct_txt} 触发规则，建议 {act} {pos}"

    def add_chat(self, type_: str, content: str, raw_text: str | None = None) -> str:
        cid = uuid.uuid4().hex[:12]
        with self._lock:
            self._con.execute(
                "INSERT INTO chat_events (id, type, content, raw_text, created_at) VALUES (?,?,?,?,?)",
                (cid, type_, content, raw_text, _now()),
            )
            self._con.commit()
        return cid

    def list_alerts(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._con.execute(
                    "SELECT * FROM alerts WHERE status=? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = self._con.execute("SELECT * FROM alerts ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def resolve_alert(self, aid: str, status: str) -> bool:
        """确认(confirmed) / 忽略(ignored)。"""
        if status not in ("confirmed", "ignored"):
            return False
        with self._lock:
            cur = self._con.execute(
                "UPDATE alerts SET status=?, resolved_at=? WHERE id=? AND status='pending'",
                (status, _now(), aid),
            )
            self._con.commit()
            return cur.rowcount > 0

    def list_chat(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute(
                "SELECT * FROM chat_events ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---- 成交 / 持仓 ----
    def record_trade(self, stock_code: str, side: str, shares: int, price: float,
                     simulated: bool = True, update_position: bool = True,
                     source: str = "simulated") -> str:
        """记录一笔成交（写入 trades 表，供交易记录展示）。

        update_position=False 时不改本地持仓 —— GUI 模式下持仓以券商同步为准，
        避免「同步过持仓 + 又按成交累加」造成重复计算。
        """
        tid = uuid.uuid4().hex[:12]
        amount = round(shares * price, 2)
        with self._lock:
            cols = [r["name"] for r in self._con.execute("PRAGMA table_info(trades)").fetchall()]
            if "source" in cols:
                self._con.execute(
                    "INSERT INTO trades (id, stock_code, side, shares, price, amount, simulated, source, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (tid, stock_code, side, int(shares), float(price), amount,
                     1 if simulated else 0, source, _now()),
                )
            else:
                self._con.execute(
                    "INSERT INTO trades (id, stock_code, side, shares, price, amount, simulated, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (tid, stock_code, side, int(shares), float(price), amount,
                     1 if simulated else 0, _now()),
                )
            if update_position:
                self._update_position_locked(stock_code, side, int(shares), float(price))
            self._con.commit()
        return tid

    def _update_position_locked(self, stock_code: str, side: str, shares: int, price: float) -> None:
        row = self._con.execute("SELECT shares, avg_cost, today_buy, trade_date FROM positions WHERE stock_code=?",
                                (stock_code,)).fetchone()
        today = _today()
        if side == "buy":
            if row is None:
                self._con.execute(
                    "INSERT INTO positions (stock_code, shares, avg_cost, today_buy, trade_date, updated_at)"
                    " VALUES (?,?,?,?,?,?)", (stock_code, shares, price, shares, today, _now()))
            else:
                old_shares, old_cost = row["shares"], row["avg_cost"]
                old_today_buy = row["today_buy"] or 0
                if row["trade_date"] != today:
                    old_today_buy = 0  # 跨天，昨日买入量清零
                new_shares = old_shares + shares
                new_cost = (old_shares * old_cost + shares * price) / new_shares  # 加权平均成本
                new_today_buy = old_today_buy + shares
                self._con.execute(
                    "UPDATE positions SET shares=?, avg_cost=?, today_buy=?, trade_date=?, updated_at=?"
                    " WHERE stock_code=?",
                    (new_shares, round(new_cost, 4), new_today_buy, today, _now(), stock_code))
        else:  # sell
            if row is None:
                return
            if row["trade_date"] != today:
                # 跨天：昨日买入量清零（今天起都可卖）
                self._con.execute("UPDATE positions SET today_buy=0, trade_date=? WHERE stock_code=?",
                                  (today, stock_code))
            remaining = row["shares"] - shares
            if remaining <= 0:
                self._con.execute("DELETE FROM positions WHERE stock_code=?", (stock_code,))
            else:
                self._con.execute("UPDATE positions SET shares=?, updated_at=? WHERE stock_code=?",
                                  (remaining, _now(), stock_code))

    def list_positions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute(
                "SELECT * FROM positions WHERE shares > 0 ORDER BY stock_code").fetchall()
        return [dict(r) for r in rows]

    def get_position(self, stock_code: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM positions WHERE stock_code=?", (stock_code,)).fetchone()
        return dict(row) if row else None

    def upsert_position(self, stock_code: str, shares: int, avg_cost: float | None,
                        today_buy: int = 0, trade_date: str | None = None) -> None:
        """直接设置持仓（用于从券商同步）。shares<=0 则删除。"""
        with self._lock:
            if shares <= 0:
                self._con.execute("DELETE FROM positions WHERE stock_code=?", (stock_code,))
            else:
                today = trade_date or _today()
                self._con.execute(
                    "INSERT INTO positions (stock_code, shares, avg_cost, today_buy, trade_date, updated_at)"
                    " VALUES (?,?,?,?,?,?)"
                    " ON CONFLICT(stock_code) DO UPDATE SET shares=excluded.shares,"
                    " avg_cost=excluded.avg_cost, today_buy=excluded.today_buy,"
                    " trade_date=excluded.trade_date, updated_at=excluded.updated_at",
                    (stock_code, int(shares), avg_cost, int(today_buy), today, _now()))
            self._con.commit()

    def list_trades(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute(
                "SELECT * FROM trades ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- 账户 ----
    def upsert_account(self, account_id: str, broker: str, initial_cash: float,
                       cash: float | None = None) -> None:
        """创建/更新账户；cash 为 None 时取 initial_cash。"""
        now = _now()
        if cash is None:
            cash = initial_cash
        with self._lock:
            self._con.execute(
                "INSERT INTO account (account_id, broker, initial_cash, cash, updated_at)"
                " VALUES (?,?,?,?,?)"
                " ON CONFLICT(account_id) DO UPDATE SET broker=excluded.broker,"
                " initial_cash=excluded.initial_cash, cash=excluded.cash, updated_at=excluded.updated_at",
                (account_id, broker, initial_cash, cash, now),
            )
            self._con.commit()

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM account WHERE account_id=?", (account_id,)).fetchone()
        return dict(row) if row else None

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute("SELECT * FROM account ORDER BY account_id").fetchall()
        return [dict(r) for r in rows]

    def update_account_cash(self, account_id: str, cash: float) -> bool:
        with self._lock:
            cur = self._con.execute(
                "UPDATE account SET cash=?, updated_at=? WHERE account_id=?",
                (cash, _now(), account_id),
            )
            self._con.commit()
            return cur.rowcount > 0

    # ---- 订单 ----
    def add_order(self, account_id: str, stock_code: str, side: str, shares: int, price: float,
                  broker_order_id: str | None = None, remark: str | None = None) -> str:
        oid = uuid.uuid4().hex[:12]
        with self._lock:
            self._con.execute(
                "INSERT INTO orders (id, broker_order_id, account_id, stock_code, side, shares,"
                " price, status, submitted_at, remark) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (oid, broker_order_id, account_id, stock_code, side, int(shares), float(price),
                 "submitted", _now(), remark),
            )
            self._con.commit()
        return oid

    def update_order(self, oid: str, **fields: Any) -> bool:
        if not fields:
            return False
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            cur = self._con.execute(f"UPDATE orders SET {sets} WHERE id=?", (*fields.values(), oid))
            self._con.commit()
            return cur.rowcount > 0

    def get_order(self, oid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        return dict(row) if row else None

    def list_orders(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._con.execute(
                    "SELECT * FROM orders WHERE status=? ORDER BY submitted_at DESC LIMIT ?",
                    (status, limit)).fetchall()
            else:
                rows = self._con.execute(
                    "SELECT * FROM orders ORDER BY submitted_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- 流水 ----
    def add_ledger(self, account_id: str, type_: str, stock_code: str | None, shares: int,
                   cash_delta: float, cash_after: float, order_id: str | None = None) -> str:
        lid = uuid.uuid4().hex[:12]
        with self._lock:
            self._con.execute(
                "INSERT INTO ledger (id, account_id, type, stock_code, shares, cash_delta,"
                " cash_after, order_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (lid, account_id, type_, stock_code, int(shares), float(cash_delta),
                 float(cash_after), order_id, _now()),
            )
            self._con.commit()
        return lid

    def list_ledger(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._con.execute(
                "SELECT * FROM ledger ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._con.close()
