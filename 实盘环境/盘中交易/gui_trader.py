# -*- coding: utf-8 -*-
"""广发易淘金 PC 版 GUI 自动化。

原理：
  截屏(mss) → OCR定位(rapidocr，精确坐标) → 点击/输入(pyautogui) → 截图 → 视觉识别(deepseek-flash)

定位策略：优先用 OCR 文字坐标（精确、稳定），视觉模型只用于「理解页面内容」。
安全：鼠标移到屏幕左上角可强制中断（pyautogui FAILSAFE）。
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import mss
import pyautogui
import requests
import win32gui
from PIL import Image

KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
URL = "https://api.deepseek.com/chat/completions"
VISION_MODEL = "deepseek-flash"
WINDOW_TITLE = "广发易淘金PC版"
SHOT_DIR = Path(r"C:\Users\Administrator\Desktop\python_venv\temp")

pyautogui.FAILSAFE = True   # 鼠标甩到左上角(0,0)强制中断
pyautogui.PAUSE = 0.03      # 每个动作后的默认停顿（0.15 太慢，一次填单有 30+ 个动作）

_OCR = None


def _ocr_engine():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR = RapidOCR()
    return _OCR


def warmup(hwnd: int | None = None) -> bool:
    """预热 OCR 引擎（首次调用要加载模型，约 1 秒开销）。

    服务启动时调一次，之后下单的 OCR 就都是 0.5 秒级的了。
    """
    try:
        from PIL import Image
        tmp = SHOT_DIR / "_warmup.png"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (120, 60), (30, 30, 30)).save(tmp)
        _ocr_engine()(str(tmp))
        try:
            tmp.unlink()
        except OSError:
            pass
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[warmup] OCR 预热失败: {exc}")
        return False


# ============================================================================
# 窗口 / 截屏
# ============================================================================

def find_window(title: str = WINDOW_TITLE) -> int | None:
    hwnd = None

    def cb(h, _):
        nonlocal hwnd
        if win32gui.IsWindowVisible(h) and title in win32gui.GetWindowText(h):
            hwnd = h

    win32gui.EnumWindows(cb, None)
    return hwnd


def activate(hwnd: int) -> None:
    """把券商窗口带到前台。"""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.35)


def shot(hwnd: int, name: str = "gf.png") -> tuple[Path, tuple[int, int]]:
    """截取窗口画面，返回 (图片路径, 窗口左上角屏幕坐标)。"""
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    out = SHOT_DIR / name
    out.parent.mkdir(parents=True, exist_ok=True)
    with mss.mss() as sct:
        img = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
        mss.tools.to_png(img.rgb, img.size, output=str(out))
    return out, (l, t)


# ============================================================================
# OCR 定位（精确）
# ============================================================================

def ocr_boxes(img_path: Path, roi: tuple[int, int, int, int] | None = None) -> list[tuple[float, float, str]]:
    """OCR 识别，返回 [(中心x, 中心y, 文字), ...]（原图像素坐标）。

    roi=(left, top, right, bottom) 时只识别该区域 —— 比全屏快约 3 倍。
    返回的坐标已换算回原图坐标系。
    """
    if roi is None:
        result, _ = _ocr_engine()(str(img_path))
        offset = (0, 0)
    else:
        from PIL import Image as _Image
        im = _Image.open(img_path)
        l, t, r, b = roi
        crop = im.crop((l, t, r, b))
        tmp = SHOT_DIR / "_roi_tmp.png"
        crop.save(tmp)
        result, _ = _ocr_engine()(str(tmp))
        offset = (l, t)
    out = []
    for box, text, _score in (result or []):
        cx = sum(p[0] for p in box) / 4 + offset[0]
        cy = sum(p[1] for p in box) / 4 + offset[1]
        out.append((cx, cy, text))
    return out


# 交易面板区域（相对窗口）：左侧菜单 + 下单面板 + 撤单页按钮
PANEL_ROI = (0, 600, 1000, 1032)
# 中央弹窗区域：二次确认框 / 结果提示框（尽量收紧，OCR 更快）
DIALOG_ROI = (600, 260, 1450, 900)


def find_text(boxes: list[tuple[float, float, str]], keyword: str,
              exact: bool = False) -> tuple[float, float, str] | None:
    """在 OCR 结果里找文字，返回 (x, y, 实际文字)。"""
    for cx, cy, text in boxes:
        if (text == keyword) if exact else (keyword in text or text in keyword):
            return cx, cy, text
    return None


def find_text_in(boxes: list[tuple[float, float, str]], keyword: str,
                 x_range: tuple[float, float] | None = None,
                 y_range: tuple[float, float] | None = None,
                 exact: bool = False) -> tuple[float, float, str] | None:
    """按区域约束找文字（避免误点同名元素，如行情区的「买」和菜单的「买入」）。"""
    for cx, cy, text in boxes:
        if x_range and not (x_range[0] <= cx <= x_range[1]):
            continue
        if y_range and not (y_range[0] <= cy <= y_range[1]):
            continue
        if (text == keyword) if exact else (keyword in text or text in keyword):
            return cx, cy, text
    return None


def click_at(screen_x: float, screen_y: float) -> None:
    _guard()   # ESC 可中止
    pyautogui.moveTo(screen_x, screen_y, duration=0)   # 瞬间移动（不平滑，更快）
    time.sleep(0.05)
    pyautogui.click()
    time.sleep(0.4)


class AbortedByUser(Exception):
    """用户按 ESC 中止脚本。"""


def _esc_pressed() -> bool:
    """检测 ESC 键是否被按下（不需要额外依赖，用 Win32 API）。"""
    try:
        import win32api
        return bool(win32api.GetAsyncKeyState(0x1B) & 0x8000)
    except Exception:
        return False


def _guard() -> None:
    """在关键操作前检查中止信号：按 ESC 或鼠标甩到左上角(FAILSAFE)都会抛出。"""
    if _esc_pressed():
        raise AbortedByUser("用户按 ESC 中止")
    if pyautogui.FAILSAFE:
        x, y = pyautogui.position()
        if x <= 2 and y <= 2:
            raise AbortedByUser("鼠标移到左上角，中止")


def _paste_text(text: str) -> bool:
    """用剪贴板粘贴文本（~50ms，比 typewrite 逐字符敲快 4 倍）。失败返回 False。"""
    try:
        import pyperclip
        pyperclip.copy(text)
        time.sleep(0.02)
        pyautogui.hotkey("ctrl", "v")
        return True
    except Exception:
        return False


def click_text(keyword: str, hwnd: int | None = None, img: Path | None = None,
               origin: tuple[int, int] | None = None, exact: bool = False) -> bool:
    """截图 → OCR 找关键词 → 点击。返回是否点到。"""
    if hwnd is None:
        hwnd = find_window()
    if img is None or origin is None:
        img, origin = shot(hwnd, "gf_tmp.png")
    boxes = ocr_boxes(img)
    hit = find_text(boxes, keyword, exact=exact)
    if not hit:
        print(f"  [click_text] 未找到「{keyword}」")
        return False
    cx, cy, text = hit
    click_at(origin[0] + cx, origin[1] + cy)
    print(f"  [click_text] 点击「{text}」于 ({origin[0] + cx:.0f},{origin[1] + cy:.0f})")
    return True


# ============================================================================
# 视觉理解（deepseek-flash）
# ============================================================================

def read_table(img_path: Path, columns: list[str], y_min: float | None = None,
               y_max: float | None = None, row_tol: float = 12, x_tol: float = 70) -> list[dict[str, str]]:
    """通用表格解析：先定位表头列名的坐标，再取每列【正下方】的值（按 x 对齐）。

    比「让视觉模型整表读」准得多 —— 不会把「可用数量」和「当前数量」看混。
    只在表头下方 y_max（默认 300px）内取数据，避免混入页面其他数字。
    """
    boxes = ocr_boxes(img_path)
    # 1. 表头定位：找「列名最集中」的那一行。
    #    不能取 y 最小的 —— 页面顶部搜索框也叫「证券代码」，会误判表头位置。
    groups: list[dict[str, Any]] = []
    for col in columns:
        cands = [(x, y) for x, y, t in boxes if t == col] or \
                [(x, y) for x, y, t in boxes if col in t]
        for x, y in cands:
            for g in groups:
                if abs(g["y"] - y) <= 10:
                    g["items"].append((col, x, y))
                    g["y"] = sum(i[2] for i in g["items"]) / len(g["items"])
                    break
            else:
                groups.append({"y": y, "items": [(col, x, y)]})
    if not groups:
        return []
    best = max(groups, key=lambda g: len(g["items"]))  # 列名最多的那行 = 表头
    header: dict[str, tuple[float, float]] = {}
    for col, x, y in best["items"]:
        if col not in header:
            header[col] = (x, y)
    hy = best["y"]
    floor = max(hy + 8, y_min or 0)
    ceil = y_max if y_max is not None else hy + 300
    # 2. 数据区文字按 y 分行
    data = sorted([(x, y, t) for x, y, t in boxes if floor < y < ceil], key=lambda b: b[1])
    rows: list[list[tuple[float, float, str]]] = []
    cur: list[tuple[float, float, str]] = []
    for b in data:
        if cur and b[1] - cur[-1][1] > row_tol:
            rows.append(cur)
            cur = []
        cur.append(b)
    if cur:
        rows.append(cur)
    # 3. 每行按「列名 x」就近取列值
    out: list[dict[str, str]] = []
    for row in rows:
        item: dict[str, str] = {}
        for col, (hx, _) in header.items():
            best, best_dx = None, x_tol
            for x, _y, t in row:
                dx = abs(x - hx)
                if dx < best_dx:
                    best_dx, best = dx, t
            if best is not None:
                item[col] = best
        if len(item) >= max(2, len(header) // 2):  # 至少半数列有值才算有效行
            out.append(item)
    return out


def read_holdings(hwnd: int) -> list[dict[str, Any]]:
    """读持仓表（精确按列对齐），返回 [{code, name, available, current, today_buy, cost, price, market_value, pnl}]。"""
    img, _ = shot(hwnd, "gf_holdings_table.png")
    cols = ["证券名称", "证券代码", "可用数量", "当前数量", "今买数量", "今卖数量",
            "成本价", "市值价", "市值", "浮动盈亏"]
    raw = read_table(img, cols)

    def num(v: str | None) -> float | None:
        if v is None:
            return None
        s = str(v).replace(",", "").replace("%", "").strip()
        try:
            return float(s)
        except ValueError:
            return None

    out = []
    for r in raw:
        code = (r.get("证券代码") or "").strip()
        # 只保留合法 A 股代码（6 位数字），滤掉指数/杂项
        if not (len(code) == 6 and code.isdigit()):
            continue
        out.append({
            "code": code,
            "name": (r.get("证券名称") or "").strip(),
            "available": num(r.get("可用数量")),
            "current": num(r.get("当前数量")),
            "today_buy": num(r.get("今买数量")),
            "today_sell": num(r.get("今卖数量")),
            "cost": num(r.get("成本价")),
            "price": num(r.get("市值价")),
            "market_value": num(r.get("市值")),
            "pnl": num(r.get("浮动盈亏")),
        })
    return out


def ask_vision(img_path: Path, prompt: str, max_w: int = 1400) -> str:
    """把截图交给 deepseek-flash 理解，返回文本。"""
    img = Image.open(img_path)
    if img.width > max_w:
        ratio = max_w / img.width
        img = img.resize((max_w, int(img.height * ratio)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    r = requests.post(URL, headers={"Authorization": f"Bearer {KEY}"}, json={
        "model": VISION_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]}],
        "temperature": 0,
    }, timeout=120)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


# ============================================================================
# 业务功能
# ============================================================================

def goto_trade_tab(tab: str, hwnd: int) -> bool:
    """切换交易面板左侧菜单：资产持仓 / 买入 / 卖出 / 撤单 / 委托查询。"""
    activate(hwnd)
    # 容错：OCR 常把「卖出」识别成「丑琳」等，用坐标规律兜底
    aliases = {
        "资产持仓": ["资产持仓", "资产"],
        "买入": ["买入", "买λ", "买人"],
        "卖出": ["卖出", "丑琳", "卖λ"],
        "撤单": ["撤单", "撒单", "撖单"],
        "委托查询": ["委托查询", "委托"],
    }
    img, origin = shot(hwnd, "gf_tab.png")
    boxes = ocr_boxes(img)
    for kw in aliases.get(tab, [tab]):
        hit = find_text(boxes, kw)
        if hit:
            cx, cy, text = hit
            click_at(origin[0] + cx, origin[1] + cy)
            time.sleep(1.2)
            print(f"  [tab] 已切到「{text}」")
            return True
    return False


def _read_funds_ocr(img_path: Path) -> dict[str, float | None]:
    """从 OCR 文字里精确提取资金数字（比视觉模型准，不会多认位数）。"""
    boxes = ocr_boxes(img_path)
    joined = " ".join(t for _, _, t in boxes)

    def grab(key: str) -> float | None:
        m = re.search(key + r"[：:]\s*([\d,]+\.?\d*)", joined)
        if not m:
            # 容错：没有冒号时取关键词后第一个数字
            m = re.search(key + r"\D{0,3}([\d,]+\.?\d*)", joined)
        if not m:
            return None
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            return None

    return {
        "total_asset": grab("总资产"),
        "available": grab("可用"),
        "cash": grab("现金"),
    }


def get_asset(hwnd: int | None = None, retry: int = 3) -> dict[str, Any]:
    """读取账户资金 + 持仓（纯本地）。

    持仓用【精确表格解析】（按列名 x 对齐），资金用【OCR 数字提取】。
    页面切换后需要渲染时间，解析为空时自动重试。
    """
    if hwnd is None:
        hwnd = find_window()
    activate(hwnd)
    pyautogui.press("esc")
    time.sleep(0.4)

    funds: dict[str, Any] = {}
    positions: list[dict[str, Any]] = []
    for attempt in range(retry):
        _click_menu(hwnd, "资产持仓")
        time.sleep(1.5 + attempt * 0.8)  # 首次给足渲染时间，重试时更久
        img, _ = shot(hwnd, "gf_asset.png")
        funds = _read_funds_ocr(img)
        positions = read_holdings(hwnd)
        if funds.get("total_asset") is not None or positions:
            break
        print(f"    [get_asset] 第 {attempt + 1} 次解析为空，重试…")
        time.sleep(1.0)

    return {
        "total_asset": funds.get("total_asset"),
        "available": funds.get("available"),
        "cash": funds.get("cash"),
        "positions": positions,
    }


def get_orders(hwnd: int | None = None) -> dict[str, Any]:
    """读取当日委托列表（纯本地 OCR 表格解析）。"""
    if hwnd is None:
        hwnd = find_window()
    goto_trade_tab("委托查询", hwnd)
    time.sleep(0.8)
    img, _ = shot(hwnd, "gf_orders.png")
    rows = read_table(img, ["委托时间", "证券名称", "证券代码", "买卖方向",
                            "委托数量", "委托价格", "成交数量", "状态"])
    orders = [r for r in rows if str(r.get("证券代码", "")).strip().isdigit()]
    return {"orders": orders}


# ============================================================================
# opencv 模板匹配（比 OCR 快 20 倍，用于定位固定样式的按钮/弹窗）
# ============================================================================

TPL_DIR = SHOT_DIR / "gui_tpl"


def _cv_match(img_path: Path, tpl_path: Path, roi: tuple[int, int, int, int] | None = None,
              threshold: float = 0.80) -> tuple[float, float, float] | None:
    """在截图里找模板图，返回 (中心x, 中心y, 相似度)（原图坐标）。找不到返回 None。

    cv2.matchTemplate 是纯像素比对（~0.2s），比 OCR（~1.4s）快得多。
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return None
    if not tpl_path.exists():
        return None
    full = cv2.imread(str(img_path))
    tpl = cv2.imread(str(tpl_path))
    if full is None or tpl is None:
        return None
    ox, oy = 0, 0
    if roi:
        l, t, r, b = roi
        full = full[t:b, l:r]
        ox, oy = l, t
    th, tw = tpl.shape[:2]
    if full.shape[0] < th or full.shape[1] < tw:
        return None
    res = cv2.matchTemplate(full, tpl, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val < threshold:
        return None
    return (ox + max_loc[0] + tw / 2, oy + max_loc[1] + th / 2, float(max_val))


def _save_template(img_path: Path, center: tuple[float, float], name: str,
                   w: int = 90, h: int = 34) -> bool:
    """从截图里以 center 为中心裁一小块存成模板（供后续 opencv 匹配）。"""
    try:
        from PIL import Image
        im = Image.open(img_path).convert("RGB")
        cx, cy = int(center[0]), int(center[1])
        box = (max(0, cx - w // 2), max(0, cy - h // 2), cx + w // 2, cy + h // 2)
        TPL_DIR.mkdir(parents=True, exist_ok=True)
        im.crop(box).save(TPL_DIR / f"{name}.png")
        return True
    except Exception:
        return False


def _find_button_fast(hwnd: int, tpl_name: str, roi: tuple[int, int, int, int] | None = None,
                      layout_key: str | None = None) -> tuple[float, float] | None:
    """快速找按钮：先 opencv 模板匹配，失败再退回缓存坐标，最后才 OCR。"""
    img, origin = shot(hwnd, "gf_find.png")
    # ① opencv 模板匹配（最快）
    hit = _cv_match(img, TPL_DIR / f"{tpl_name}.png", roi=roi)
    if hit:
        return hit[0], hit[1]
    # ② 缓存坐标
    if layout_key:
        layout = _load_layout()
        if layout.get(layout_key):
            xy = layout[layout_key]
            return float(xy[0]), float(xy[1])
    return None


# ============================================================================
# 坐标缓存（校准一次 → 后续直接点位，跳过 OCR，下单可到 2 秒级）
# ============================================================================

LAYOUT_FILE = SHOT_DIR / "gui_layout.json"


def _load_layout() -> dict[str, Any]:
    """读缓存的界面坐标（相对窗口）。"""
    try:
        if LAYOUT_FILE.exists():
            return json.loads(LAYOUT_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_layout(layout: dict[str, Any]) -> None:
    try:
        LAYOUT_FILE.write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def calibrate(hwnd: int | None = None) -> dict[str, Any]:
    """校准：用 OCR 测一次所有关键位置，存进缓存。返回校准结果。

    只需在「窗口大小/位置或界面布局变化」后重跑一次。
    """
    if hwnd is None:
        hwnd = find_window()
    activate(hwnd)
    pyautogui.press("esc")
    time.sleep(0.4)

    layout: dict[str, Any] = {"window_size": None}

    # ① 左侧菜单
    _click_menu(hwnd, "资产持仓")
    time.sleep(0.8)
    img, origin = shot(hwnd, "gf_cal_menu.png")
    boxes = ocr_boxes(img)
    for name, aliases in [("买入", ["买入"]), ("卖出", ["卖出", "丑琳"]), ("撤单", ["撤单", "撒单"])]:
        for a in aliases:
            hit = find_text_in(boxes, a, x_range=(0, 150))
            if hit:
                layout[f"menu_{name}"] = [round(hit[0]), round(hit[1])]
                break

    # ② 下单面板输入框（进买入页测量）
    _click_menu(hwnd, "买入")
    time.sleep(1.2)
    located = _locate_panel(hwnd, "买入")
    if located:
        fields, _ = located
        for label, xy in fields.items():
            key = "submit" if label == "_submit" else label
            layout[key] = [round(xy[0]), round(xy[1])]

    l, t, r, b = win32gui.GetWindowRect(hwnd)
    layout["window_size"] = [r - l, b - t]
    _save_layout(layout)
    return layout


def _callbacks_cached(layout: dict[str, Any], hwnd: int) -> bool:
    """缓存是否仍可用（窗口大小一致）。"""
    size = layout.get("window_size")
    if not size:
        return False
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return abs((r - l) - size[0]) <= 4 and abs((b - t) - size[1]) <= 4


def place_order_fast(action: str, code: str, price: float, shares: int,
                     hwnd: int | None = None, confirm: bool = True) -> dict[str, Any]:
    """快速下单：直接用缓存坐标点击，不走 OCR（2 秒级）。

    缓存失效（窗口尺寸变了）时自动回退到 OCR 定位版 place_order。
    """
    if hwnd is None:
        hwnd = find_window()
    if not hwnd:
        return {"ok": False, "error": "未找到广发易淘金窗口"}
    layout = _load_layout()
    if not _callbacks_cached(layout, hwnd) or not layout.get("证券代码"):
        print("    [快速模式] 无有效校准缓存，回退 OCR 定位…")
        return place_order(action, code, price, shares, hwnd=hwnd, confirm=confirm)

    activate(hwnd)
    label = "买入" if action == "buy" else "卖出"
    t0 = time.time()
    timing: dict[str, float] = {}

    def mark(key: str, t_start: float) -> float:
        timing[key] = round(time.time() - t_start, 2)
        return time.time()

    print(f"[快速下单] {label} {code} {price} x {shares}")

    l, t = win32gui.GetWindowRect(hwnd)[:2]

    def click_rel(key: str, dx: float = 0, dy: float = 0):
        _guard()   # ESC / 左上角 可中止
        xy = layout[key]
        pyautogui.moveTo(l + xy[0] + dx, t + xy[1] + dy, duration=0)   # 瞬间移动
        pyautogui.click()
        time.sleep(0.06)

    def fill_rel(key: str, value: str):
        """点击输入框 → 彻底清空原值 → 输入新值。

        清空用【6 次 Backspace + 6 次 Delete】：
          - Backspace 删光标**左侧**，Delete 删光标**右侧**
          - 各 6 次 → 光标停在任何位置都能清空（价格/代码最长 7 字符）
          - 不依赖 Ctrl+A（在这类 Electron 输入框里经常失效）
        输入用 typewrite 逐字符敲 —— ⚠️ 实测该输入框**不支持 Ctrl+V 粘贴**，
        用剪贴板会填不进去（踩过坑）。
        """
        click_rel(key)
        time.sleep(0.08)
        for _ in range(6):              # 删光标左侧
            pyautogui.press("backspace")
        for _ in range(6):              # 删光标右侧
            pyautogui.press("delete")
        time.sleep(0.05)
        pyautogui.typewrite(str(value), interval=0.012)
        time.sleep(0.08)

    t1 = time.time()
    try:
        _guard()
        pyautogui.press("esc")
        time.sleep(0.1)
        click_rel(f"menu_{label}")          # 切到买入/卖出面板
        time.sleep(0.35)
        t2 = mark("切换面板", t1)
        fill_rel("证券代码", code)
        time.sleep(0.25)
        t3 = mark("填代码", t2)
        fill_rel("委托价格", f"{price:.2f}")
        fill_rel("委托数量", str(int(shares)))
        time.sleep(0.15)
        t4 = mark("填价格+数量", t3)
        _guard()                             # 提交前最后一道检查
        click_rel("submit")                  # 点提交（触发二次确认弹窗）
        time.sleep(0.4)
        t5 = mark("点提交", t4)
        confirmed = _confirm_dialog(hwnd, timeout=1.5, layout=layout)  # 优先用缓存坐标
        t6 = mark("二次确认", t5)
        judge, closed = _dialog_shot_and_judge(hwnd, label)   # 判断结果 + 顺手关掉提示弹窗
        t7 = mark("结果判断+关弹窗", t6)
    except AbortedByUser as exc:
        print(f"[快速下单] 已中止：{exc}")
        return {"ok": False, "aborted": True, "message": f"用户中止（{exc}）",
                "elapsed": round(time.time() - t0, 2), "timing": timing}
    dt = time.time() - t0
    print(f"[快速下单] 耗时明细: {timing} | 合计 {dt:.1f} 秒（关闭 {closed} 个弹窗）")
    return {"ok": True, "submitted": True, "confirmed": confirmed,
            "elapsed": round(dt, 2), "timing": timing, "closed": closed, "judge": judge}


# ============================================================================
# 下单操作（方案 B：填单 + 自动提交，OCR 自适应定位）
# ============================================================================

def _find_and_click(hwnd: int, keyword: str, dx: float = 0.0, dy: float = 0.0,
                    x_range: tuple[float, float] | None = None,
                    y_range: tuple[float, float] | None = None,
                    timeout: float = 3.0) -> bool:
    """截图 → OCR 找文字（可限定区域）→ 点击。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        img, origin = shot(hwnd, "gf_locate.png")
        boxes = ocr_boxes(img)
        hit = find_text_in(boxes, keyword, x_range=x_range, y_range=y_range)
        if hit:
            cx, cy, text = hit
            click_at(origin[0] + cx + dx, origin[1] + cy + dy)
            print(f"    点击「{text}」@({cx + dx:.0f},{cy + dy:.0f})")
            return True
        time.sleep(0.4)
    print(f"    未找到「{keyword}」")
    return False


# 左侧交易菜单的 OCR 别名（「卖出」「撤单」常被识别错）+ 相对间距兜底
_MENU_ALIASES = {
    "资产持仓": ["资产持仓", "资产"],
    "买入": ["买入"],
    "卖出": ["卖出", "丑琳", "卖λ", "卖出λ"],
    "撤单": ["撤单", "撒单", "撖单", "撒单"],
    "委托查询": ["委托查询"],
    "对买对卖": ["对买对卖"],
}
_MENU_DY = {"买入": 0, "卖出": 37, "撤单": 75, "对买对卖": 112}  # 相对「买入」的 y 间距


def _click_menu(hwnd: int, name: str) -> bool:
    """点击左侧交易菜单（别名匹配 + 相对位置兜底）。

    如果当前不在交易页（左侧菜单不存在），先点顶部「交易」标签切过去。
    """
    img, origin = shot(hwnd, "gf_menu.png")
    boxes = ocr_boxes(img)
    # 不在交易页？先切到「交易」标签
    if not find_text_in(boxes, "资产持仓", x_range=(0, 160)):
        tab = find_text_in(boxes, "交易", x_range=(240, 420), y_range=(0, 45))
        if tab:
            click_at(origin[0] + tab[0], origin[1] + tab[1])
            time.sleep(1.5)
            img, origin = shot(hwnd, "gf_menu.png")
            boxes = ocr_boxes(img)
    for alias in _MENU_ALIASES.get(name, [name]):
        hit = find_text_in(boxes, alias, x_range=(0, 150))
        if hit:
            cx, cy, text = hit
            click_at(origin[0] + cx, origin[1] + cy)
            print(f"    菜单「{text}」@({cx:.0f},{cy:.0f})")
            return True
    # 兜底：用「买入」做基准按间距推算
    base = find_text_in(boxes, "买入", x_range=(0, 150))
    if base and name in _MENU_DY:
        cx = base[0]
        cy = base[1] + _MENU_DY[name]
        click_at(origin[0] + cx, origin[1] + cy)
        print(f"    菜单「{name}」(按间距推算) @({cx:.0f},{cy:.0f})")
        return True
    print(f"    未找到菜单「{name}」")
    return False


# 下单面板里的输入框：用「委托类型」做锚点（该词只在面板出现，持仓表格没有），
# 再用相对偏移定位各输入框 —— 面板位置会变（有时在中央、有时贴左侧），所以不能写死坐标。
_FIELD_REL = [("证券代码", -30), ("委托价格", 32), ("委托数量", 92)]  # 相对锚点的 y 偏移
_FIELD_DX = 67          # 标签 → 输入框的 x 偏移
_SUBMIT_REL = (150, 210)  # 提交按钮相对锚点的 y 搜索范围


def _locate_panel(hwnd: int, submit_label: str = "买入") -> tuple[dict[str, tuple[float, float]], tuple[int, int]] | None:
    """定位下单面板的输入框和提交按钮坐标（相对窗口）。找不到面板返回 None。"""
    img, origin = shot(hwnd, "gf_panel.png")
    boxes = ocr_boxes(img)
    anchor = find_text_in(boxes, "委托类型")
    if not anchor:
        return None
    ax, ay = anchor[0], anchor[1]
    out: dict[str, tuple[float, float]] = {}
    for label, dy in _FIELD_REL:
        hit = find_text_in(boxes, label, x_range=(ax - 90, ax + 90),
                           y_range=(ay + dy - 18, ay + dy + 18))
        if hit:
            out[label] = (hit[0] + _FIELD_DX, hit[1])
    # 提交按钮（买入/卖出），「卖出」常被 OCR 误读，用别名兜底
    sub_aliases = [submit_label]
    if submit_label == "卖出":
        sub_aliases += ["丑琳", "卖λ", "卖出λ"]
    sub = None
    for alias in sub_aliases:
        sub = find_text_in(boxes, alias, x_range=(ax - 150, ax + 500),
                           y_range=(ay + _SUBMIT_REL[0], ay + _SUBMIT_REL[1]))
        if sub:
            break
    if sub:
        out["_submit"] = (sub[0], sub[1])
    print(f"    面板锚点(委托类型)=({ax:.0f},{ay:.0f}) 定位到: "
          + ", ".join(f"{k}=({v[0]:.0f},{v[1]:.0f})" for k, v in out.items()))
    return out, origin


def _fill_field(hwnd: int, label: str, value: str, fields: dict, origin: tuple[int, int]) -> bool:
    """点击已定位的输入框，清空后填值（OCR 自适应路径）。

    清空用【6 次 Backspace + 6 次 Delete】，不依赖 Ctrl+A。
    """
    xy = fields.get(label)
    if not xy:
        print(f"    未定位到输入框「{label}」")
        return False
    click_at(origin[0] + xy[0], origin[1] + xy[1])
    time.sleep(0.15)
    for _ in range(6):
        pyautogui.press("backspace")
    for _ in range(6):
        pyautogui.press("delete")
    time.sleep(0.1)
    pyautogui.typewrite(str(value), interval=0.02)   # ⚠️ 该输入框不支持 Ctrl+V
    time.sleep(0.2)
    print(f"    {label} ← {value}")
    return True


# 下单/撤单结果判断的关键词（纯本地 OCR 匹配，不联网）
_FAIL_KEYWORDS = [
    "委托失败", "下单失败", "撤单失败", "失败", "资金不足", "可用不足", "可用数量不足",
    "不足", "废单", "错误", "无效", "超出", "超过", "不允许", "禁止", "不能", "无法",
]
_OK_KEYWORDS = [
    "已报", "已成交", "部分成交", "委托成功", "提交成功", "撤单成功", "已撤",
    "成交提醒", "您的账户已成交", "委托已提交", "已受理",
]


def judge_by_ocr(img_path: Path, action: str = "") -> dict[str, Any]:
    """纯本地判断下单/撤单结果：用 OCR 文字匹配成功/失败关键词。

    只识别中央弹窗区域（比全屏快约 3 倍），不调用任何网络接口。
    """
    boxes = ocr_boxes(img_path, roi=DIALOG_ROI)
    if not boxes:  # ROI 没识别到文字 → 退回全屏
        boxes = ocr_boxes(img_path)
    lines = [t for _, _, t in boxes]
    text = " ".join(lines)

    # ① 失败关键词优先（出现"失败/不足"等）
    for kw in _FAIL_KEYWORDS:
        for t in lines:
            if kw in t:
                return {"ok": False, "message": t.strip(), "matched": kw}

    # ② 成功关键词
    for kw in _OK_KEYWORDS:
        for t in lines:
            if kw in t:
                return {"ok": True, "message": t.strip(), "matched": kw}

    # ③ 没匹配到提示 → 看有没有"确认弹窗"（说明还没提交完）
    if find_text_in(boxes, "确定", x_range=(400, 1700)) and \
       find_text_in(boxes, "取消", x_range=(400, 1700)):
        return {"ok": False, "message": "仍有确认弹窗未处理", "uncertain": True}

    return {"ok": True, "message": "未检测到错误提示（视为已提交）", "uncertain": True}


def judge_boxes(boxes: list[tuple[float, float, str]]) -> dict[str, Any]:
    """用已 OCR 的文本块判断成功/失败（不重复 OCR）。"""
    lines = [t for _, _, t in boxes]
    for kw in _FAIL_KEYWORDS:
        for t in lines:
            if kw in t:
                return {"ok": False, "message": t.strip(), "matched": kw}
    for kw in _OK_KEYWORDS:
        for t in lines:
            if kw in t:
                return {"ok": True, "message": t.strip(), "matched": kw}
    if find_text_in(boxes, "确定", x_range=(400, 1700)) and \
       find_text_in(boxes, "取消", x_range=(400, 1700)):
        return {"ok": False, "message": "仍有确认弹窗未处理", "uncertain": True}
    return {"ok": True, "message": "未检测到错误提示（视为已提交）", "uncertain": True}


def _dialog_shot_and_judge(hwnd: int, action: str, use_vision: bool = False,
                          wait: float = 0.4, retry: int = 3) -> tuple[str, int]:
    """提交后处理提示弹窗：**opencv 优先**（快），失败才退回 OCR（慢）。

    策略：
      ① opencv 模板匹配「确定」按钮（~0.2s）→ 命中就点掉
      ② 没模板时：OCR 找一次「确定」，**顺手把按钮截图存成模板**（下次就能用 opencv）
      ③ 都没找到：只等待，绝不乱点（防重复下单）

    ⚠️ 安全约束：整个流程最多点一次；OCR 路径下按钮必须落在中央弹窗区域。
    """
    time.sleep(wait)
    img, origin = shot(hwnd, "gf_result.png")
    tpl = TPL_DIR / "confirm.png"   # ⚠️ 必须英文名：cv2.imread 不支持中文路径

    # ① opencv 模板匹配（最快，纯像素比对）
    if tpl.exists():
        hit = _cv_match(img, tpl, roi=DIALOG_ROI, threshold=0.72)
        if hit:
            click_at(origin[0] + hit[0], origin[1] + hit[1])
            print(f"    [opencv] 命中「确定」模板 @({hit[0]:.0f},{hit[1]:.0f}) 相似度{hit[2]:.2f}")
            return "[opencv] 提示弹窗已关闭", 1

    # ② 没模板 → OCR 找一次，并学习模板
    boxes = ocr_boxes(img, roi=DIALOG_ROI) or ocr_boxes(img)
    res = judge_boxes(boxes)
    close_btn = find_text_in(boxes, "确定", x_range=(680, 1520), y_range=(270, 830))
    if close_btn:
        cx, cy = close_btn[0], close_btn[1]
        _save_template(img, (cx, cy), "confirm")   # 学会模板，下次用 opencv
        click_at(origin[0] + cx, origin[1] + cy)
        print(f"    [OCR] 找到「确定」@({cx:.0f},{cy:.0f})，已存模板供下次 opencv 使用")
        tag = "成功" if res.get("ok") else "失败"
        return f"[本地判断·{tag}] {res.get('message', '')}", 1

    # ③ 啥也没找到 → 不点，只报告
    if use_vision:
        return "[vision] " + ask_vision(img, f"券商点击「{action}」后结果？"), 0
    return "[opencv/OCR] 未检测到提示弹窗（视为已提交）", 0


def _confirm_dialog(hwnd: int, timeout: float = 4.0, layout: dict[str, Any] | None = None) -> bool:
    """若出现确认弹窗（同时有「确定」和「取消」按钮），点「确定」。返回是否点了。

    优先用缓存的「确定」坐标直接点（快）；没有缓存时才 OCR 找（首次）。
    """
    # ① 有缓存坐标 → 直接点（~0.2 秒）
    if layout and layout.get("确定"):
        xy = layout["确定"]
        l, t = win32gui.GetWindowRect(hwnd)[:2]
        pyautogui.moveTo(l + xy[0], t + xy[1], duration=0)   # 瞬间移动
        pyautogui.click()
        time.sleep(0.25)
        print(f"    二次确认：点缓存坐标「确定」@({xy[0]},{xy[1]})")
        return True

    # ② 无缓存 → OCR 找，并把找到的位置写回缓存
    deadline = time.time() + timeout
    while time.time() < deadline:
        img, origin = shot(hwnd, "gf_confirm.png")
        boxes = ocr_boxes(img, roi=DIALOG_ROI)
        if not boxes:
            boxes = ocr_boxes(img)
        ok_btn = find_text_in(boxes, "确定", x_range=(400, 1700))
        cancel_btn = find_text_in(boxes, "取消", x_range=(400, 1700))
        if ok_btn and cancel_btn:  # 同时有确定+取消 → 是确认弹窗
            cx, cy, _ = ok_btn
            click_at(origin[0] + cx, origin[1] + cy)
            print(f"    二次确认：点击「确定」@({cx:.0f},{cy:.0f})")
            if layout is not None:  # 记住这个位置，下次直接用
                layout["确定"] = [round(cx), round(cy)]
                _save_layout(layout)
            time.sleep(0.35)
            return True
        time.sleep(0.2)
    print("    （未出现确认弹窗）")
    return False


def close_dialogs(hwnd: int, max_close: int = 3, layout: dict[str, Any] | None = None) -> int:
    """关闭当前所有残留弹窗（成功/失败提示框等）。返回关掉的数量。

    每轮都先 OCR 确认弹窗仍在才点 —— 避免无脑连点（会误触界面其他元素）。
    """
    closed = 0
    for _ in range(max_close):
        img, origin = shot(hwnd, "gf_close.png")
        boxes = ocr_boxes(img, roi=DIALOG_ROI) or ocr_boxes(img)
        hit = None
        for kw in ("确定", "关闭", "知道了", "好的"):
            hit = find_text_in(boxes, kw, x_range=(350, 1750))
            if hit:
                break
        if not hit:
            break  # 没有弹窗了
        cx, cy, _ = hit
        click_at(origin[0] + cx, origin[1] + cy)
        time.sleep(0.3)
        closed += 1
    return closed


def place_order(action: str, code: str, price: float, shares: int,
                hwnd: int | None = None, confirm: bool = True) -> dict[str, Any]:
    """下单（买入/卖出）。action: buy / sell。

    流程：切到买入(卖出)面板 → 定位输入框 → 填代码/价格/数量 → 点提交 → 二次确认 → 判断结果。
    """
    if hwnd is None:
        hwnd = find_window()
    if not hwnd:
        return {"ok": False, "error": "未找到广发易淘金窗口"}
    activate(hwnd)

    label = "买入" if action == "buy" else "卖出"
    print(f"[下单] {label} {code} {price} x {shares}")

    # 1. 切到下单面板（点左侧菜单区）
    pyautogui.press("esc")
    time.sleep(0.4)
    if not _click_menu(hwnd, label):
        return {"ok": False, "error": f"未找到「{label}」菜单"}
    time.sleep(1.0)

    # 2. 定位面板输入框
    located = _locate_panel(hwnd, label)
    if not located:
        return {"ok": False, "error": "未找到下单面板（委托类型锚点缺失）"}
    fields, origin = located

    # 3. 填表
    if not _fill_field(hwnd, "证券代码", code, fields, origin):
        return {"ok": False, "error": "未定位到证券代码输入框"}
    time.sleep(0.6)
    _fill_field(hwnd, "委托价格", f"{price:.2f}", fields, origin)
    _fill_field(hwnd, "委托数量", str(int(shares)), fields, origin)

    if not confirm:
        return {"ok": True, "submitted": False, "message": "已填单（未提交）"}

    # 4. 点提交按钮
    located2 = _locate_panel(hwnd, label)
    if located2 and "_submit" in located2[0]:
        fields2, origin2 = located2
        sx, sy = fields2["_submit"]
    elif "_submit" in fields:
        sx, sy = fields["_submit"]
    else:
        return {"ok": False, "error": f"未找到提交按钮「{label}」"}
    click_at(origin[0] + sx, origin[1] + sy)
    print(f"    点击提交按钮 @({sx:.0f},{sy:.0f})")

    # 5. 二次确认（委托确认弹窗 → 点「确定」）
    await_confirm = _confirm_dialog(hwnd)

    # 6. 判断结果 + 关弹窗
    judge, closed = _dialog_shot_and_judge(hwnd, label)
    print("[结果]", judge[:300])
    return {"ok": True, "submitted": True, "confirmed": await_confirm,
            "closed": closed, "judge": judge}


def cancel_all(hwnd: int | None = None, confirm: bool = True) -> dict[str, Any]:
    """撤单：切到撤单页 → 点「全撤」→ 二次确认 → 判断结果。"""
    if hwnd is None:
        hwnd = find_window()
    if not hwnd:
        return {"ok": False, "error": "未找到广发易淘金窗口"}
    activate(hwnd)
    print("[撤单] 全部撤单")

    pyautogui.press("esc")
    time.sleep(0.4)
    if not _click_menu(hwnd, "撤单"):
        return {"ok": False, "error": "未找到「撤单」菜单"}
    time.sleep(1.2)

    img, origin = shot(hwnd, "gf_cancel_page.png")
    boxes = ocr_boxes(img)

    # 没有可撤委托？
    if find_text_in(boxes, "暂时没有可以撤销的委托"):
        print("    当前没有可撤委托")
        return {"ok": True, "cancelled": False, "message": "没有可撤委托"}

    # 找「全撤」按钮：在撤单页按钮行（y≈655-700），「撤」常被 OCR 认成「撒」
    hit = None
    for alias in ["全撒", "全撤", "撒买", "撤买", "撒卖", "撤卖"]:
        hit = find_text_in(boxes, alias, x_range=(150, 700), y_range=(650, 702))
        if hit:
            break
    if not hit:
        return {"ok": False, "error": "未找到「全撤」按钮（可能没有可撤委托）"}
    cx, cy, text = hit
    click_at(origin[0] + cx, origin[1] + cy)
    print(f"    点击「{text}」@({cx:.0f},{cy:.0f})")

    confirmed = False
    if confirm:
        confirmed = _confirm_dialog(hwnd)

    time.sleep(1.5)
    img2, _ = shot(hwnd, "gf_cancel_result.png")
    # 纯本地判断：看委托是否已撤（无委托 / 状态变"已撤"）
    res = judge_by_ocr(img2, "撤单")
    boxes2 = ocr_boxes(img2)
    no_more = bool(find_text_in(boxes2, "暂时没有可以撤销的委托"))
    judge = (f"[本地判断] 提示「{res.get('message')}」；"
             + ("当前已无未撤委托" if no_more else "仍有未撤委托"))
    print("[结果]", judge)
    return {"ok": bool(res.get("ok")) or no_more, "cancelled": True,
            "confirmed": confirmed, "no_more": no_more, "judge": judge}


def get_orders_hint(hwnd: int | None = None) -> str:
    """看当前有无可撤委托（优先 OCR 精确判断，避免视觉模型把撤单页误判成持仓页）。"""
    if hwnd is None:
        hwnd = find_window()
    activate(hwnd)
    pyautogui.press("esc")
    time.sleep(0.4)
    _click_menu(hwnd, "撤单")
    time.sleep(1.2)
    img, _ = shot(hwnd, "gf_cancel_check.png")
    boxes = ocr_boxes(img)

    # ① 明确的「无委托」提示
    if find_text_in(boxes, "暂时没有可以撤销的委托") or find_text_in(boxes, "没有可以撤销"):
        return "当前没有可撤销的委托"

    # ② 用表格解析读委托列表（列名对齐，稳）
    rows = read_table(img, ["委托时间", "证券名称", "证券代码", "买卖方向",
                            "委托数量", "委托价格", "状态"])
    valid = [r for r in rows if str(r.get("证券代码", "")).strip().isdigit()]
    if valid:
        lines = [f"可撤委托 {len(valid)} 笔："]
        for r in valid:
            lines.append(f"  {r.get('委托时间','')} {r.get('证券代码','')} {r.get('证券名称','')} "
                         f"{r.get('买卖方向','')} {r.get('委托数量','')}股 @ {r.get('委托价格','')} [{r.get('状态','')}]")
        return "\n".join(lines)

    # ③ 表格没解析出来 → 纯本地兜底（不联网）
    return "撤单页未解析到委托列表（可能列表为空或列名变动）"



if __name__ == "__main__":
    h = find_window()
    if not h:
        print("未找到广发易淘金窗口")
        raise SystemExit(1)
    print("窗口句柄:", h)
    print("\n=== 账户资产 ===")
    print(json.dumps(get_asset(h), ensure_ascii=False, indent=2))
