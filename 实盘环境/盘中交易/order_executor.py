# -*- coding: utf-8 -*-
"""下单执行器：可插拔接口 + QMT API 实现 + 模拟实现。

规则触发 → 用户确认 → OrderExecutor.place_order() 下单。前端/规则引擎只依赖抽象接口，
后续「GUI 界面识别自动操控」只需新写一个 GuiAutoExecutor 实现同一接口。

- SimulatedExecutor：模拟下单（测试 + 未来模拟模式），只记录不真实下单。
- QmtApiExecutor：xtquant 独立交易连接真实下单（需 QMT 环境，离线无法验证）。
- 纯逻辑（股数换算 / round_lot / 涨跌停）可离线单测。
"""
from __future__ import annotations

from typing import Any


# ============================================================================
# 纯逻辑（可离线测试）
# ============================================================================

def round_lot(volume: float) -> int:
    """向下取整到 100 股。"""
    return int(volume) // 100 * 100


def change_percent_limit(stock_code: str) -> float | None:
    """涨跌停阈值（%）：主板 9.5%，创业板/科创板 19.5%，其他（北交所等）返回 None。"""
    raw = str(stock_code or "").split(".")[0]
    if raw.startswith("30") or raw.startswith("688"):
        return 19.5
    if raw.startswith("60") or raw.startswith("00"):
        return 9.5
    return None


def is_limit_hit(stock_code: str, change_pct: float | None) -> bool:
    """是否已触及涨/跌停（触及则不追单）。"""
    limit = change_percent_limit(stock_code)
    if limit is None or change_pct is None:
        return False
    return abs(change_pct) >= limit


def compute_shares(position: dict | None, price: float | None, total_asset: float | None = None) -> int:
    """仓位 → 股数（100 股取整）。position 三选一：position_pct / amount / shares。"""
    if not position or price is None or price <= 0:
        return 0
    if "shares" in position and position["shares"] is not None:
        return round_lot(position["shares"])
    if "amount" in position and position["amount"] is not None:
        return round_lot(float(position["amount"]) / price)
    if "position_pct" in position and position["position_pct"] is not None:
        if total_asset is None or total_asset <= 0:
            return 0
        return round_lot(total_asset * float(position["position_pct"]) / 100 / price)
    return 0


def position_from_rule(rule: dict) -> dict | None:
    """从规则 dict 提取结构化仓位（position_pct / amount / shares 三选一）。"""
    for f in ("position_pct", "amount", "shares"):
        if f in rule and rule[f] is not None:
            return {f: rule[f]}
    return None


def _first_price(v: Any) -> float | None:
    """从盘口字段取第一个价格。

    行情缓存里 ask_price/bid_price 是【五档数组字符串】（如 "[16.79, 16.8, ...]"），
    需要取出第一档；也可能是单个数字。
    """
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s:
        return None
    if s.startswith("["):
        import json as _json
        try:
            arr = _json.loads(s.replace("'", '"'))
            if arr:
                return float(arr[0])
        except Exception:
            pass
        import re as _re
        m = _re.search(r"[\d.]+", s)
        return float(m.group(0)) if m else None
    try:
        return float(s)
    except ValueError:
        return None


def order_price(quote: dict[str, Any], side: str) -> float | None:
    """对手价：买→卖一价(ask)，卖→买一价(bid)；盘口缺失退回最新价。"""
    if side in ("buy", "add"):
        return _first_price(quote.get("ask_price")) or _first_price(quote.get("last_price"))
    return _first_price(quote.get("bid_price")) or _first_price(quote.get("last_price"))


# ============================================================================
# 抽象接口
# ============================================================================

class OrderExecutor:
    name: str = "abstract"

    def is_available(self) -> bool:
        return False

    def place_order(self, stock_code: str, action: str, position: dict | None,
                    quote: dict[str, Any], total_asset: float | None = None) -> dict:
        """下单。返回 {ok, order_id, message, simulated}。"""
        raise NotImplementedError


# ============================================================================
# 模拟执行器
# ============================================================================

class SimulatedExecutor(OrderExecutor):
    name = "simulated"
    DEFAULT_ASSET = 1_000_000.0  # 模拟模式默认总资产（用于 position_pct 换算股数）

    def is_available(self) -> bool:
        return True

    def place_order(self, stock_code, action, position, quote, total_asset=None) -> dict:
        price = quote.get("last_price")
        if total_asset is None:
            total_asset = self.DEFAULT_ASSET
        shares = compute_shares(position, price, total_asset)
        return {
            "ok": True,
            "order_id": f"sim_{stock_code}_{action}",
            "message": f"【模拟】{action} {stock_code} {shares}股 @ {price}",
            "simulated": True,
            "shares": shares,
        }


# ============================================================================
# QMT 真实执行器（需 QMT 环境，离线无法验证）
# ============================================================================

class QmtApiExecutor(OrderExecutor):
    """xtquant 独立交易连接下单。QMT 客户端需已运行并登录。

    参数（环境变量）：
      QMT_USERDATA_DIR —— QMT 用户数据目录（如 D:\\qmt\\userdata_mini）
      QMT_ACCOUNT_ID   —— 资金账号
    """

    name = "qmt"

    def __init__(self, userdata_dir: str | None = None, account_id: str | None = None):
        import os
        self.userdata_dir = userdata_dir or os.getenv("QMT_USERDATA_DIR", "")
        self.account_id = account_id or os.getenv("QMT_ACCOUNT_ID", "")
        self._trader = None
        self._account = None
        self._connected = False

    def _ensure_connected(self) -> bool:
        if self._connected:
            return True
        try:
            from xtquant.xttrader import XtQuantTrader, XtQuantTraderCallback
            from xtquant.xttype import StockAccount
        except Exception:
            return False
        if not self.userdata_dir or not self.account_id:
            return False
        try:
            class _Cb(XtQuantTraderCallback):
                pass
            self._trader = XtQuantTrader(self.userdata_dir, 10000 + hash(self.account_id) % 9000)
            self._trader.register_callback(_Cb())
            self._trader.start()
            self._trader.connect()
            self._account = StockAccount(self.account_id, "STOCK")
            self._connected = True
        except Exception:
            self._connected = False
        return self._connected

    def is_available(self) -> bool:
        return self._ensure_connected()

    def get_total_asset(self) -> float:
        if not self._ensure_connected():
            return 0.0
        try:
            from xtquant import xtdata
            assets = self._trader.query_stock_asset(self._account)
            if not assets:
                return 0.0
            a = assets[0]
            for field in ("cash", "total_asset", "market_value"):
                v = getattr(a, field, None)
                if v:
                    return float(v)
            return 0.0
        except Exception:
            return 0.0

    def place_order(self, stock_code, action, position, quote, total_asset=None) -> dict:
        if action not in ("buy", "sell", "add", "reduce", "clear"):
            return {"ok": False, "order_id": "", "message": f"不支持的动作 {action}", "simulated": False}

        price = order_price(quote, action)  # 对手价：买→卖一，卖→买一
        change_pct = quote.get("change_pct")

        # 涨跌停校验：涨停不追买，跌停不追卖
        if action in ("buy", "add") and is_limit_hit(stock_code, change_pct) and (change_pct or 0) > 0:
            return {"ok": False, "order_id": "", "message": f"{stock_code} 已涨停，不追买", "simulated": False}
        if action in ("sell", "reduce", "clear") and is_limit_hit(stock_code, change_pct) and (change_pct or 0) < 0:
            return {"ok": False, "order_id": "", "message": f"{stock_code} 已跌停，不追卖", "simulated": False}

        if not self._ensure_connected():
            return {"ok": False, "order_id": "", "message": "QMT 交易连接不可用", "simulated": False}

        try:
            from xtquant import xtconstant
        except Exception:
            return {"ok": False, "order_id": "", "message": "xtquant 不可用", "simulated": False}

        if total_asset is None:
            total_asset = self.get_total_asset()

        shares = compute_shares(position, price, total_asset)
        if shares <= 0:
            return {"ok": False, "order_id": "", "message": f"计算出的股数为 0（{position}）", "simulated": False}

        order_type = xtconstant.STOCK_BUY if action in ("buy", "add") else xtconstant.STOCK_SELL
        try:
            order_id = self._trader.order_stock(
                self._account, stock_code, order_type, shares,
                xtconstant.FIX_PRICE, price, "盘中交易", "盘中交易",
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "order_id": "", "message": f"下单异常: {exc}", "simulated": False}

        return {
            "ok": bool(order_id),
            "order_id": str(order_id),
            "message": f"{stock_code} {action} {shares}股 已提交 (order_id={order_id})",
            "simulated": False,
            "shares": shares,
        }


# ============================================================================
# 广发易淘金 GUI 自动化执行器（截屏 + OCR 定位 + 点击）
# ============================================================================

class GuiAutoExecutor(OrderExecutor):
    """通过 GUI 自动化操作「广发易淘金 PC 版」下单 / 撤单。

    依赖 gui_trader 模块（mss 截屏 + rapidocr 精确定位 + pyautogui 点击）。
    前置条件：广发易淘金已运行并登录。
    """

    name = "gui"

    def __init__(self):
        import gui_trader  # 同目录
        self._gui = gui_trader

    def is_available(self) -> bool:
        try:
            return self._gui.find_window() is not None
        except Exception:
            return False

    def _query_total_asset(self) -> float:
        """从券商软件读总资产（用于 position_pct 换算）。"""
        try:
            a = self._gui.get_asset()
            v = a.get("total_asset")
            return float(v) if v else 1_000_000.0
        except Exception:
            return 1_000_000.0

    def place_order(self, stock_code, action, position, quote, total_asset=None) -> dict:
        if action not in ("buy", "sell", "add", "reduce", "clear"):
            return {"ok": False, "message": f"GUI 不支持的动作 {action}", "simulated": False}
        if not self.is_available():
            return {"ok": False, "message": "未找到广发易淘金窗口（请先打开并登录）", "simulated": False}

        price = order_price(quote, action)
        if price is None or float(price) <= 0:
            return {"ok": False, "message": "无有效委托价格", "simulated": False}

        if total_asset is None:
            total_asset = self._query_total_asset()
        shares = compute_shares(position, price, total_asset)
        if shares <= 0 and action != "clear":
            return {"ok": False, "message": f"计算出的股数为 0（{position}）", "simulated": False}

        side = "buy" if action in ("buy", "add") else "sell"
        try:
            # 优先走「快速模式」（用校准缓存坐标，跳过 OCR，约 5 秒）
            if hasattr(self._gui, "place_order_fast"):
                res = self._gui.place_order_fast(side, stock_code, float(price), int(shares), confirm=True)
            else:
                res = self._gui.place_order(side, stock_code, float(price), int(shares), confirm=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"GUI 下单异常: {exc}", "simulated": False}

        judge = (res.get("judge") or "").replace("\n", " ")
        if res.get("aborted"):
            return {"ok": False, "message": res.get("message", "用户中止"), "simulated": False}
        ok = bool(res.get("ok")) and ("失败" not in judge)
        elapsed = res.get("elapsed")
        tag = f"（{elapsed}s）" if elapsed else ""
        return {
            "ok": ok,
            "message": f"GUI {side} {stock_code} {shares}股 @ {price:.2f}{tag} | {judge[:150]}",
            "simulated": False,
            "shares": int(shares) if ok else 0,
        }

    def cancel_all(self) -> dict:
        """全部撤单。"""
        try:
            return self._gui.cancel_all(confirm=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"GUI 撤单异常: {exc}"}


def get_executor(mode: str = "simulated") -> OrderExecutor:
    """按模式取执行器。mode: simulated / qmt / gui。"""
    if mode == "qmt":
        return QmtApiExecutor()
    if mode == "gui":
        return GuiAutoExecutor()
    return SimulatedExecutor()
