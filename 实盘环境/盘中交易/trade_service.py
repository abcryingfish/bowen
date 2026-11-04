# -*- coding: utf-8 -*-
"""盘中交易服务：HTTP API + 每 3 秒轮询规则触发。

端口 8092（仅监听本机 127.0.0.1，后续再接主站转发 + 外部只读）。

流程：自然语言 → ds_parser 解析规则 → 存 trade_store → 轮询线程每 3 秒读行情缓存
检验启用规则 → 触发则生成待确认 alert + QQ 聊天流事件 → 前端确认/忽略。

本服务只新增，不碰任何现有文件；行情缓存、历史日线均为只读。
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ds_parser
import order_executor
import rule_engine
import signal_reader
from trade_store import TradeStore, _today, DB_PATH

import os

PORT = int(os.getenv("TRADE_PORT", "8092"))   # 可用环境变量改端口（如 GUI 版跑 8093）
# 规则轮询间隔：越小触发越快，但 CPU 占用越高。
# 注意行情缓存本身由 工具\实时行情写入SQLite.py 每 3 秒刷新一次，
# 所以本值小于 3 秒时，实际延迟下限由行情缓存决定。
POLL_INTERVAL_SEC = float(os.getenv("TRADE_POLL_SEC", "1"))
# 事件驱动参数：
#   WATCH_INTERVAL_SEC —— 只做一次文件 stat 的检测间隔（极轻量，微秒级）
#   FALLBACK_POLL_SEC  —— 兜底：行情文件长时间不变时也定期检查一次（防行情脚本挂掉后规则永不触发）
WATCH_INTERVAL_SEC = float(os.getenv("TRADE_WATCH_SEC", "0.15"))
FALLBACK_POLL_SEC = float(os.getenv("TRADE_FALLBACK_SEC", "5"))
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "可视化" / "盘中交易"


def _is_trading_time() -> bool:
    """是否 A 股连续竞价交易时段（9:30-11:30, 13:00-15:00）。

    设置环境变量 TRADE_TEST_MODE=1 可忽略时间限制（测试/演示用）。
    """
    import os
    if os.getenv("TRADE_TEST_MODE"):
        return True
    from datetime import datetime
    hm = datetime.now().strftime("%H:%M")
    return ("09:30" <= hm <= "11:30") or ("13:00" <= hm <= "15:00")


class TradeEngine:
    def __init__(self, store: TradeStore, executor: order_executor.OrderExecutor | None = None):
        self.store = store
        self.executor = executor or order_executor.SimulatedExecutor()
        self._running = False
        self._thread: threading.Thread | None = None
        self.last_poll_at: str = ""
        self.last_error: str = ""

    # ---- 轮询 ----
    def poll_once(self) -> None:
        if not _is_trading_time():
            self.last_error = "非交易时段（9:30-11:30, 13:00-15:00）"
            return
        quotes = rule_engine.load_quotes()
        if not quotes:
            self.last_error = "行情缓存为空"
            return
        rules = self.store.list_rules(status="enabled")
        if not rules:
            self.last_poll_at = _now()
            return
        positions = self.store.list_positions()
        position_costs = {p["stock_code"]: p["avg_cost"] for p in positions}
        history_cache: dict[str, object] = {}
        for r in rules:
            if self.store.get_triggered_day(r["id"]) == _today():
                continue  # 当日已触发，去重
            result = rule_engine.evaluate_rule(
                r["rule"], quotes=quotes, history_cache=history_cache, position_costs=position_costs
            )
            if result.get("triggered"):
                self.store.mark_rule_triggered(r["id"])
                if r.get("execution_mode", "review") == "auto":
                    # 无条件执行：直接下单
                    self.execute_auto_rule(r, result["snapshot"])
                else:
                    # 审核执行：生成待确认
                    self.store.add_alert(r, result["snapshot"])
        self.last_poll_at = _now()
        self.last_error = ""

    def _cache_signature(self) -> tuple:
        """行情缓存的「变化签名」：主文件 + WAL/SHM 的最大 mtime 与总大小。

        SQLite 开启 WAL 时新数据可能只落进 -wal 文件，主文件 mtime 不变，
        所以要把这几个文件一起看，否则检测不到更新。
        """
        path = rule_engine.latest_cache_path()
        if not path or not path.exists():
            return ()
        best_mtime = 0.0
        total_size = 0
        for suffix in ("", "-wal", "-shm"):
            f = Path(str(path) + suffix) if suffix else path
            try:
                st = f.stat()
                best_mtime = max(best_mtime, st.st_mtime)
                total_size += st.st_size
            except OSError:
                continue
        return (round(best_mtime, 3), total_size)

    def _loop(self) -> None:
        """事件驱动：行情缓存一变就立刻检查规则（替代固定间隔轮询）。

        每 WATCH_INTERVAL_SEC 秒只做一次极轻量的文件 stat（不读数据库、不算指标）；
        只有发现 mtime/大小变化才真正执行规则，所以触发延迟 ≈ WATCH_INTERVAL_SEC。
        另设 FALLBACK_POLL_SEC 兜底，防止行情脚本挂掉后规则永远不再检查。
        """
        last_sig: tuple | None = None
        last_poll = 0.0
        while self._running:
            try:
                now = time.time()
                sig = self._cache_signature()
                changed = bool(sig) and sig != last_sig
                if changed or (now - last_poll) >= FALLBACK_POLL_SEC:
                    last_sig = sig
                    last_poll = now
                    self.poll_once()          # 行情已更新（或兜底到点）→ 立刻检查规则
                    continue                  # 不睡，紧接着再看一次（行情可能连续更新）
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
            time.sleep(WATCH_INTERVAL_SEC)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def status(self) -> dict:
        return {
            "port": PORT,
            "polling": self._running,
            "poll_interval_sec": POLL_INTERVAL_SEC,
            "last_poll_at": self.last_poll_at,
            "last_error": self.last_error,
            "cache_path": str(rule_engine.latest_cache_path() or ""),
            "enabled_rules": len(self.store.list_rules(status="enabled")),
            "pending_alerts": len(self.store.list_alerts(status="pending")),
            "positions": len(self.store.list_positions()),
            "executor": self.executor.name,
            "executor_available": self.executor.is_available(),
        }

    def _total_asset(self, account_id: str = "default") -> float:
        """总资产 = 现金 + 持仓市值（实时价，无价用成本）。"""
        cash = 0.0
        for a in self.store.list_accounts():
            if a.get("account_id") == account_id:
                cash = a.get("cash", 0.0) or 0.0
                break
        quotes = rule_engine.load_quotes()
        securities = 0.0
        for p in self.store.list_positions():
            q = quotes.get(p["stock_code"])
            price = q.get("last_price") if q else (p.get("avg_cost") or 0.0)
            securities += (p.get("shares") or 0) * price
        return cash + securities

    def _place_order(self, stock_code: str, action: str, position: dict | None, quote: dict,
                     account_id: str = "default") -> dict:
        """下单前校验账户（买入资金 / 卖出可卖），不足则阻止；成功后记录成交 + 更新现金 + 记流水。"""
        price = quote.get("last_price")
        pos = self.store.get_position(stock_code)
        total_shares = pos["shares"] if pos else 0
        today_buy = (pos["today_buy"] if pos else 0) or 0
        available = max(0, total_shares - today_buy)
        acct = self.store.get_account(account_id)
        cash = (acct.get("cash") if acct else 0.0) or 0.0

        # 计算股数（clear = 卖全部可卖）
        if action == "clear":
            position = {"shares": available}
            shares = available
        else:
            shares = order_executor.compute_shares(position, price, self._total_asset(account_id))

        # 账户校验（资金 / T+1 可卖）
        if action in ("buy", "add"):
            if shares <= 0:
                return {"ok": False, "message": "买入股数为 0，请检查仓位设置"}
            need = shares * (price or 0)
            if need > cash:
                return {"ok": False, "message": f"买入 {shares} 股需 {need:,.0f} 元，可用现金仅 {cash:,.0f} 元，资金不足"}
        elif action in ("sell", "reduce", "clear"):
            if shares <= 0:
                return {"ok": False, "message": f"{stock_code} 无可卖持仓（今日买入不可卖）"}
            if shares > available:
                return {"ok": False, "message": f"卖出 {shares} 股超出可卖 {available} 股（T+1 限制）"}

        result = self.executor.place_order(stock_code, action, position, quote)
        is_gui = getattr(self.executor, "name", "") == "gui"
        if result.get("ok") and result.get("shares", 0) > 0:
            side = "buy" if action in ("buy", "add") else "sell"
            shares_done = result.get("shares", 0)
            amount = shares_done * (price or 0)
            # 记录成交（GUI 模式不改本地持仓 —— 持仓以券商同步为准，避免重复累加）
            self.store.record_trade(stock_code, side, shares_done, price or 0,
                                    simulated=result.get("simulated", True),
                                    update_position=not is_gui,
                                    source="gui" if is_gui else "simulated")
            if is_gui:
                # GUI 模式：下单成交后从券商同步真实持仓/资金
                try:
                    self.sync_broker_account(account_id)
                except Exception as exc:  # noqa: BLE001
                    print(f"[下单后同步失败] {exc}", flush=True)
            else:
                new_cash = cash - amount if side == "buy" else cash + amount
                self.store.update_account_cash(account_id, new_cash)
                self.store.add_ledger(account_id, side, stock_code,
                                      shares_done if side == "buy" else -shares_done,
                                      -amount if side == "buy" else amount, new_cash)
        return result

    def _place_with_retry(self, stock_code: str, action: str, position: dict | None,
                          quote: dict, account_id: str = "default", max_retry: int = 3) -> dict:
        """对手价下单，未成交自动追价重挂（买+0.01、卖-0.01，最多 max_retry 次）。"""
        # 补盘口数据（对手价需要 ask/bid）
        if not quote.get("ask_price") or not quote.get("bid_price"):
            quotes = rule_engine.load_quotes()
            q = quotes.get(stock_code)
            if q:
                quote = {**quote, "ask_price": q.get("ask_price"), "bid_price": q.get("bid_price")}
        base = order_executor.order_price(quote, action)
        for attempt in range(max_retry + 1):
            adj = dict(quote)
            if base is not None:
                tick = 0.01 * attempt
                if action in ("buy", "add"):
                    adj["ask_price"] = round(base + tick, 2)
                    adj["last_price"] = round(base + tick, 2)
                else:
                    adj["bid_price"] = round(base - tick, 2)
                    adj["last_price"] = round(base - tick, 2)
            result = self._place_order(stock_code, action, position, adj, account_id)
            if result.get("ok") and result.get("shares", 0) > 0:
                if attempt > 0:
                    result["message"] = f"{result.get('message', '')}（追价 {attempt} 次成交）"
                return result
            if attempt >= max_retry:
                return {"ok": False, "message": result.get("message") or f"追价 {max_retry} 次仍未成交，请手动处理"}
        return {"ok": False, "message": "追价失败"}

    def confirm_alert(self, alert: dict) -> dict:
        """确认待确认项并下单。"""
        rid = alert.get("rule_id")
        rule_row = self.store.get_rule(rid) if rid else None
        position = order_executor.position_from_rule(rule_row.get("rule", {})) if rule_row else None
        quote = {"last_price": alert.get("last_price"), "change_pct": alert.get("change_pct")}
        return self._place_with_retry(alert.get("stock_code"), alert.get("action"), position, quote)

    def execute_auto_rule(self, rule_row: dict, snapshot: dict) -> dict:
        """无条件执行：规则触发后直接下单，不弹窗审核；执行完毕后删除规则。"""
        position = order_executor.position_from_rule(rule_row.get("rule", {}))
        quote = {"last_price": snapshot.get("last_price"), "change_pct": snapshot.get("change_pct")}
        result = self._place_with_retry(rule_row.get("stock_code"), rule_row.get("action"), position, quote)
        name = rule_row.get("stock_name") or rule_row.get("stock_code")
        raw_text = rule_row.get("raw_text")
        self.store.add_chat("system", f"{name} 触发规则（无条件执行），自动下单", raw_text=raw_text)
        self.store.add_chat("order", result.get("message", "下单失败"), raw_text=raw_text)
        self.store.delete_rule(rule_row.get("id"))  # 执行完毕，删除条件单
        return result

    @staticmethod
    def _stock_name(code: str) -> str:
        try:
            import polars as pl
            from rule_schema import load_universe
            universe = load_universe()
            hit = universe.filter(pl.col("htsc_code") == code)
            if hit.height:
                return hit["name"][0]
        except Exception:
            pass
        return code

    def sync_broker_account(self, account_id: str = "default", replace: bool = True) -> dict:
        """从券商软件（GUI）同步账户资金 + 持仓到本地库。

        券商持仓表有「可用数量」「当前数量」「今买数量」三列，
        同步时按 T+1 语义写入：today_buy = 当前数量 - 可用数量。
        replace=True 时完全以券商为准（清掉本地多余的旧持仓）。
        """
        try:
            import gui_trader
            a = gui_trader.get_asset()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"读取券商账户失败: {exc}"}
        if not a or a.get("error"):
            return {"ok": False, "error": (a or {}).get("error", "读取失败")}

        positions = a.get("positions") or []
        has_funds_data = any(a.get(key) is not None for key in ("total_asset", "available", "cash"))
        if not positions and not has_funds_data:
            return {"ok": False, "error": "未识别到账户资金或持仓，未更新本地账户"}

        cash = a.get("available")
        if cash is None:
            cash = a.get("cash")
        if cash is not None:
            self.store.update_account_cash(account_id, float(cash))

        from rule_schema import resolve_stock
        broker_codes: set[str] = set()
        n = 0
        for p in positions:
            code = str(p.get("code") or "")
            if not code.isdigit() or len(code) != 6:
                continue
            current = int(p.get("current") or 0)
            available = int(p.get("available") or 0)
            today_buy = max(0, current - available)  # T+1：不可卖部分
            full_code = resolve_stock(code) or code
            broker_codes.add(full_code)
            if current > 0:
                self.store.upsert_position(full_code, current, p.get("cost"), today_buy)
                n += 1
        # 完全同步：清掉本地有、券商没有的持仓
        if replace:
            for pos in self.store.list_positions():
                if pos["stock_code"] not in broker_codes:
                    self.store.upsert_position(pos["stock_code"], 0, None)
        return {"ok": True, "synced": n, "cash": cash, "total_asset": a.get("total_asset")}

    def account_summary(self) -> dict:
        """账户详情：现金资产 + 证券资产 + 持仓（现价/浮盈亏/可卖）+ 委托记录 + 挂单。"""
        accounts = self.store.list_accounts()
        positions = self.store.list_positions()
        trades = self.store.list_trades(100)
        open_orders = [
            o for o in self.store.list_orders() if o["status"] in ("submitted", "partial")
        ]

        quotes = rule_engine.load_quotes()
        cash_asset = sum(a.get("cash", 0.0) or 0.0 for a in accounts)
        securities_asset = 0.0
        total_pnl = 0.0

        pos_detail = []
        for p in positions:
            code = p["stock_code"]
            q = quotes.get(code) if quotes else None
            last = q.get("last_price") if q else None
            shares = p.get("shares", 0) or 0
            avg_cost = p.get("avg_cost", 0) or 0.0
            today_buy = p.get("today_buy", 0) or 0
            available = max(0, shares - today_buy)
            market_value = shares * last if last else shares * avg_cost
            pnl = (last - avg_cost) * shares if last else 0.0
            pnl_pct = (last / avg_cost - 1) * 100 if (last and avg_cost) else 0.0
            securities_asset += market_value
            total_pnl += pnl
            pos_detail.append({
                "stock_code": code,
                "name": self._stock_name(code),
                "shares": shares,
                "available_shares": available,
                "today_buy": today_buy,
                "avg_cost": round(avg_cost, 4),
                "last_price": last,
                "market_value": round(market_value, 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
            })

        return {
            "accounts": accounts,
            "cash_asset": round(cash_asset, 2),
            "securities_asset": round(securities_asset, 2),
            "total_asset": round(cash_asset + securities_asset, 2),
            "total_pnl": round(total_pnl, 2),
            "positions": pos_detail,
            "trades": trades,
            "open_orders": open_orders,
        }


def _now() -> str:
    import datetime
    return datetime.datetime.now().strftime("%H:%M:%S")


class Handler(BaseHTTPRequestHandler):
    engine: TradeEngine = None  # 由 main 注入

    def _json(self, status: int, payload: dict, head: bool = False) -> None:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 65536:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _route(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        body = self._read_body() if self.command in ("POST", "DELETE") else {}

        if path == "/api/status" and self.command == "GET":
            self._json(200, self.engine.status())
            return

        if path == "/api/quotes" and self.command == "POST":
            codes = body.get("codes")
            if not isinstance(codes, list) or not codes:
                self._json(400, {"error": "codes 为空"})
                return
            quotes = rule_engine.load_quotes()
            from rule_schema import load_universe
            name_map = {r["htsc_code"]: r["name"] for r in load_universe().iter_rows(named=True)}
            out = []
            for code in codes:
                q = quotes.get(code)
                if q is None:
                    continue
                out.append({
                    "htsc_code": code,
                    "name": name_map.get(code, code),
                    "last_price": q.get("last_price"),
                    "last_close": q.get("last_close"),
                    "change_pct": rule_engine.compute_metric(q, "change_pct"),
                })
            self._json(200, {"quotes": out})
            return

        # ---- 规则 ----
        if path == "/api/rule/parse" and self.command == "POST":
            instruction = str(body.get("instruction", "")).strip()
            history = body.get("history")
            if not instruction:
                self._json(400, {"ok": False, "errors": ["instruction 为空"]})
                return
            result = ds_parser.parse_instruction(
                instruction, history if isinstance(history, list) else None
            )
            self._json(200, result)
            return

        if path == "/api/rule" and self.command == "POST":
            raw_text = str(body.get("raw_text", "")).strip()
            rule = body.get("rule")
            if not raw_text or not isinstance(rule, dict):
                self._json(400, {"ok": False, "errors": ["需要 raw_text 和 rule"]})
                return
            ok, errors = __import__("rule_schema", fromlist=["validate_rule"]).validate_rule(rule)
            if not ok:
                self._json(400, {"ok": False, "errors": errors})
                return
            if not rule.get("stock_code"):
                from rule_schema import resolve_stock
                rule["stock_code"] = resolve_stock(str(rule.get("stock", "")))
            rid = self.engine.store.add_rule(raw_text, rule)
            self._json(200, {"ok": True, "id": rid})
            return

        if path == "/api/rules" and self.command == "GET":
            self._json(200, {"rules": self.engine.store.list_rules()})
            return

        if path.startswith("/api/rule/") and path.endswith("/toggle") and self.command == "POST":
            rid = path.split("/")[3]
            status = body.get("status", "paused")
            ok = self.engine.store.set_rule_status(rid, status)
            self._json(200 if ok else 404, {"ok": ok})
            return

        if path.startswith("/api/rule/") and self.command == "DELETE":
            rid = path.split("/")[3]
            ok = self.engine.store.delete_rule(rid)
            self._json(200 if ok else 404, {"ok": ok})
            return

        # ---- 触发 / 聊天 ----
        if path == "/api/alerts" and self.command == "GET":
            status = qs.get("status", ["pending"])[0]
            self._json(200, {"alerts": self.engine.store.list_alerts(status)})
            return

        if path.startswith("/api/alert/") and path.endswith("/resolve") and self.command == "POST":
            aid = path.split("/")[3]
            status = body.get("status", "confirmed")
            ok = self.engine.store.resolve_alert(aid, status)
            if ok:
                alert = self.engine.store.list_alerts()
                target = next((a for a in alert if a["id"] == aid), None)
                if target and status == "confirmed":
                    rule_row = self.engine.store.get_rule(target.get("rule_id")) or {}
                    raw_text = rule_row.get("raw_text")
                    self.engine.store.add_chat("user", f"已确认 {target['message']}", raw_text=raw_text)
                    # GUI 模式下：下单前先从券商同步账户/持仓，保证 T+1 可卖判断准确
                    if self.engine.executor.name == "gui":
                        try:
                            sync = self.engine.sync_broker_account()
                            print(f"[同步券商账户] {sync}", flush=True)
                        except Exception as exc:  # noqa: BLE001
                            print(f"[同步券商账户失败] {exc}", flush=True)
                    order_result = self.engine.confirm_alert(target)
                    if order_result.get("ok"):
                        self.engine.store.add_chat("order", order_result.get("message", "下单成功"), raw_text=raw_text)
                    else:
                        self.engine.store.add_chat("order", f"下单失败：{order_result.get('message')}", raw_text=raw_text)
                    self.engine.store.delete_rule(target.get("rule_id"))  # 执行完毕删除条件单
                elif target:
                    rule_row = self.engine.store.get_rule(target.get("rule_id")) or {}
                    raw_text = rule_row.get("raw_text")
                    self.engine.store.add_chat("user", f"已忽略 {target['message']}", raw_text=raw_text)
                    self.engine.store.delete_rule(target.get("rule_id"))  # 忽略后也删除条件单
            self._json(200 if ok else 404, {"ok": ok})
            return

        if path == "/api/chat" and self.command == "GET":
            limit = int(qs.get("limit", ["200"])[0])
            self._json(200, {"events": self.engine.store.list_chat(limit)})
            return

        if path == "/api/positions" and self.command == "GET":
            self._json(200, {"positions": self.engine.store.list_positions()})
            return

        if path == "/api/trades" and self.command == "GET":
            limit = int(qs.get("limit", ["100"])[0])
            self._json(200, {"trades": self.engine.store.list_trades(limit)})
            return

        if path == "/api/account" and self.command == "GET":
            self._json(200, self.engine.account_summary())
            return

        if path == "/api/broker/asset" and self.command == "GET":
            # 从券商软件（广发易淘金 GUI）实时读取账户 + 持仓
            try:
                import gui_trader
                self._json(200, gui_trader.get_asset())
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"读取券商账户失败: {exc}"})
            return

        if path == "/api/broker/cancel" and self.command == "POST":
            # 券商软件撤单
            try:
                import gui_trader
                self._json(200, gui_trader.cancel_all(confirm=True))
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"撤单失败: {exc}"})
            return

        if path == "/api/broker/sync" and self.command == "POST":
            # 从券商软件同步账户资金 + 持仓到本地
            self._json(200, self.engine.sync_broker_account())
            return

        if path == "/api/broker/orders" and self.command == "GET":
            try:
                import gui_trader
                self._json(200, {"hint": gui_trader.get_orders_hint()})
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"读取委托失败: {exc}"})
            return

        if path == "/api/signals/summary" and self.command == "GET":
            self._json(200, signal_reader.latest_signals_summary())
            return

        if path == "/api/signals" and self.command == "GET":
            code = qs.get("code", [""])[0]
            # The GUI trade page is intentionally limited to signals from today.
            # Ignore the legacy `days` query parameter instead of exposing history.
            self._json(200, {"signals": signal_reader.signals_for_code(code)})
            return

        if path == "/api/search" and self.command == "GET":
            q = qs.get("q", [""])[0]
            from rule_schema import search_stocks
            self._json(200, {"results": search_stocks(q)})
            return

        self._json(404, {"error": "not found"})

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api"):
            self._route()
        else:
            self._serve_static(path)

    def _serve_static(self, path: str) -> None:
        """serve 前端页面（可视化/盘中交易/index.html），让 http://127.0.0.1:8092/ 自包含可用。"""
        if path in ("/", "/index.html"):
            path = "/index.html"
        file = (FRONTEND_DIR / path.lstrip("/")).resolve()
        if file.is_file() and FRONTEND_DIR in file.parents:
            data = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        self._route()

    def do_DELETE(self) -> None:
        self._route()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, fmt: str, *args) -> None:
        return


def backup_db_once() -> None:
    """启动时备份 trade.db（每天一份，保留最近 30 份），防止数据意外丢失。

    备份目录：D:/database/intraday_trade/backup/trade_YYYYMMDD.db
    """
    import shutil
    from datetime import datetime
    if not DB_PATH.exists():
        return
    backup_dir = DB_PATH.parent / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    today_backup = backup_dir / f"trade_{today}.db"
    if today_backup.exists():
        return  # 今天已备份过，跳过
    shutil.copy2(DB_PATH, today_backup)
    backups = sorted(backup_dir.glob("trade_*.db"))
    for old in backups[:-30]:
        try:
            old.unlink(missing_ok=True)
        except OSError:
            pass
    print(f"[备份] 已备份到 {today_backup}", flush=True)


def main() -> int:
    import os
    print(f"[服务启动] {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} port={PORT}", flush=True)
    backup_db_once()
    store = TradeStore()
    # 初始化默认账户（占位：QMT 通道、初始资金 100 万，后续可改）
    if not store.list_accounts():
        store.upsert_account("default", "qmt", 1_000_000.0)
    # 执行器：simulated(默认) / qmt / gui(广发易淘金 GUI 自动化)
    exec_mode = os.getenv("TRADE_EXECUTOR", "simulated")
    executor = order_executor.get_executor(exec_mode)
    engine = TradeEngine(store, executor)
    print(f"[执行器] {executor.name} (可用={executor.is_available()})", flush=True)
    # GUI 模式：预热 OCR 引擎（首个单子能快 ~1 秒），并确保坐标缓存可用
    if exec_mode == "gui":
        try:
            import gui_trader
            gui_trader.warmup()
            layout = gui_trader._load_layout()
            if not layout.get("证券代码"):
                print("[校准] 首次运行，正在测量界面坐标（约 25 秒）…", flush=True)
                gui_trader.calibrate()
            print("[OCR] 已预热；坐标缓存就绪", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[GUI 预热失败] {exc}", flush=True)
    engine.start()
    Handler.engine = engine

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[盘中交易服务] http://127.0.0.1:{PORT}/api/status（轮询 {POLL_INTERVAL_SEC}s）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"[服务中断] {time.strftime('%Y-%m-%d %H:%M:%S')} 收到 KeyboardInterrupt（控制台中断）", flush=True)
    finally:
        engine.stop()
        store.close()
        server.server_close()
        print(f"[服务结束] {time.strftime('%Y-%m-%d %H:%M:%S')} 清理完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
