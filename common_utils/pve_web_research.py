# -*- coding: utf-8 -*-
"""
pve_web_research.py — 波峰波谷事件联网研究模块（供子代理调用）。
已验证渠道（2026-09-10，本机直连可用）：
- 东方财富公告列表 + 公告全文  ✓
- Bing RSS 搜索（直连，format=rss） ✓
- 新浪财经个股新闻列表  ✓（需专用解析）
- 搜狗搜索 HTML 解析  ⚠️（尽力而为）
注意：web_search 工具 API key 失效；本地代理(7897)对 DDG/Bing 无效 → 全部直连。
"""
import re
import time
import html as _html
import requests
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "Chrome/125 Safari/537.36")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": DEFAULT_UA})


def _clean(h: str) -> str:
    h = re.sub(r"<script[\s\S]*?</script>", " ", h)
    h = re.sub(r"<style[\s\S]*?</style>", " ", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = _html.unescape(h)
    h = re.sub(r"[\t ]+", " ", h)
    h = re.sub(r"\n\s*\n+", "\n", h)
    return h.strip()


def fetch_body(url: str, timeout: int = 20) -> str:
    try:
        r = SESSION.get(url, timeout=timeout)
        r.encoding = r.apparent_encoding or "utf-8"
        return _clean(r.text)
    except Exception as e:
        return f"[fetch error: {e}]"


# ================= 1. 东方财富公告 =================

def get_announcements(stock_code: str, max_pages: int = 8, page_size: int = 50) -> list[dict]:
    """
    东方财富公告列表。stock_code: '000858.SZ' 或 '000858'。
    返回按日期倒序: [{date,title,art_code,url}]
    """
    code = stock_code.split(".")[0][:6]
    results = []
    for page in range(1, max_pages + 1):
        url = "https://np-anotice-stock.eastmoney.com/api/security/ann"
        params = {"sr": "-1", "page_size": str(page_size), "page_index": str(page),
                  "ann_type": "A", "client_source": "web", "stock_list": code}
        try:
            r = SESSION.get(url, params=params, timeout=15)
            lst = r.json().get("data", {}).get("list", [])
            if not lst:
                break
            for it in lst:
                art = it.get("art_code", "")
                results.append({
                    "date": str(it.get("notice_date", ""))[:10],
                    "title": it.get("title", ""),
                    "art_code": art,
                    "url": (f"https://data.eastmoney.com/notices/detail/{code}/"
                            f"{art}.html" if art else ""),
                })
        except Exception:
            break
        time.sleep(0.4)
    # 去重（按 art_code）
    seen, uniq = set(), []
    for x in results:
        if x["art_code"] not in seen:
            seen.add(x["art_code"])
            uniq.append(x)
    return uniq


def get_announcement_text(art_code: str) -> str:
    """公告全文纯文本。"""
    if not art_code:
        return ""
    url = (f"https://np-cnotice-stock.eastmoney.com/api/content/ann"
           f"?art_code={art_code}&client_source=web")
    try:
        data = SESSION.get(url, timeout=15).json()
        d = data.get("data") or {}
        content = d.get("notice_content") or d.get("content") or ""
        return _clean(content) if content else ""
    except Exception:
        return ""


# ================= 2. 新浪财经个股新闻 =================

def get_sina_news(stock_code: str, max_pages: int = 3) -> list[dict]:
    """
    新浪财经个股新闻列表（vCB_AllNewsStock）。
    返回 [{date,title,url}]，date 尽力解析。
    """
    code = stock_code.split(".")[0][:6]
    ex = "sz" if ".SZ" in stock_code.upper() else "sh"
    results = []
    for page in range(1, max_pages + 1):
        url = (f"https://vip.stock.finance.sina.com.cn/corp/go.php/"
               f"vCB_AllNewsStock/symbol/{ex}{code}.phtml?page={page}")
        try:
            r = SESSION.get(url, timeout=15)
            r.encoding = r.apparent_encoding or "gbk"
            h = r.text
        except Exception:
            break
        # 新闻区 datelist 内格式: 日期时间 + <a target='_blank' href='URL'>标题</a>
        m = re.search(r'<div[^>]*id="datelist"[^>]*>(.*?)</div>\s*(?:</div>|<div)', h, re.S)
        region = m.group(1) if m else h
        items = re.findall(
            r"(\d{4}-\d{2}-\d{2})[^<]*<a[^>]*href='(https?://[^']+)'[^>]*>(.*?)</a>",
            region, re.S)
        for mdate, link, title in items:
            title = _clean(title)[:120]
            if len(title) < 4 or "更多" in title:
                continue
            results.append({"date": mdate, "title": title, "url": link})
        time.sleep(0.4)
    seen, uniq = set(), []
    for x in results:
        if x["title"] not in seen:
            seen.add(x["title"])
            uniq.append(x)
    return uniq[:120]


# ================= 3. Bing RSS 搜索（直连） =================

def bing_search(query: str, n: int = 8) -> list[dict]:
    """Bing RSS 搜索，返回 [{title,url,snippet}]。"""
    url = "https://www.bing.com/search?format=rss&q=" + quote_plus(query)
    try:
        r = SESSION.get(url, timeout=15)
        root = ET.fromstring(r.text)
    except Exception:
        return []
    out = []
    for it in root.iter("item"):
        def g(t):
            el = it.find(t)
            return el.text or "" if el is not None and el.text else ""
        out.append({"title": _clean(g("title"))[:150],
                    "url": g("link"),
                    "snippet": _clean(g("description"))[:250]})
        if len(out) >= n:
            break
    return out


# ================= 4. 搜狗搜索 =================

def sogou_search(query: str, n: int = 6) -> list[dict]:
    """搜狗搜索（v2：data-url 优先，支持 /link 跳转）。"""
    url = "https://www.sogou.com/web?query=" + quote_plus(query)
    try:
        r = SESSION.get(url, timeout=15)
        r.encoding = 'utf-8'
        h = r.text
    except Exception:
        return []
    results = []
    blocks = re.split(r'<div class="vrwrap"', h)
    if len(blocks) == 1:
        blocks = re.split(r'<h3', h)
    for b in blocks[1:]:
        mt = re.search(r'<a[^>]*>(.*?)</a>', b, re.S)
        title = _html.unescape(_clean(mt.group(1))) if mt else ''
        if not title or len(title) < 3:
            continue
        # data-url 优先（真实 URL）
        md = re.search(r'data-url="([^"]+)"', b)
        href = ''
        if md:
            href = md.group(1)
        else:
            ml = re.search(r'href="(/link\?url=[^"]+)"', b)
            if ml:
                href = 'https://www.sogou.com' + ml.group(1)
        ms = re.search(r'(?:str_info|text-rows-2|fz-mid)[^>]*>(.*?)</(?:p|div)>', b, re.S)
        snip = _clean(ms.group(1)) if ms else ''
        results.append({"title": title[:150], "url": href, "snippet": snip[:250]})
        if len(results) >= n:
            break
    return results


# ================= 5. 综合搜索 =================

def search(query: str, n: int = 8) -> list[dict]:
    """多引擎综合：bing 优先，sogou 补充。"""
    res = bing_search(query, n=n)
    if len(res) < 3:
        try:
            res2 = sogou_search(query, n=n)
            seen = {x["url"] for x in res}
            for x in res2:
                if x["url"] not in seen and len(res) < n:
                    res.append(x)
                    seen.add(x["url"])
        except Exception:
            pass
    return res[:n]


def search_for_signal(stock_name: str, stock_code: str, date: str, signal_type: str) -> list[dict]:
    """针对某信号日期做定向搜索。"""
    code = stock_code.split(".")[0]
    ym = date[:7]
    yyyy = date[:4]
    if signal_type == "peak":
        qs = [f"{stock_name} {code} {ym} 上涨 原因", f"{stock_name} {code} {yyyy} 利好 上涨",
              f"{stock_name} {ym} 股价 大涨"]
    else:
        qs = [f"{stock_name} {code} {ym} 下跌 原因", f"{stock_name} {code} {yyyy} 利空 下跌",
              f"{stock_name} {ym} 股价 大跌"]
    out = []
    for q in qs[:2]:
        out.extend(search(q, n=4))
        time.sleep(0.8)
    return out[:8]


# ================= 工具信息 =================

KNOWN = {
    "000333.SZ": "美的集团", "600690.SH": "海尔智家", "000858.SZ": "五粮液",
    "600519.SH": "贵州茅台", "600887.SH": "伊利股份", "002304.SZ": "洋河股份",
    "000568.SZ": "泸州老窖", "002032.SZ": "苏泊尔", "002508.SZ": "老板电器",
    "002705.SZ": "新宝股份", "002242.SZ": "九阳股份", "000651.SZ": "格力电器",
    "600519.SH": "贵州茅台",
}


def get_stock_name(stock_code: str) -> str:
    return KNOWN.get(stock_code, stock_code.split(".")[0])


if __name__ == "__main__":
    import sys, io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    code = sys.argv[1] if len(sys.argv) > 1 else "000858.SZ"
    name = get_stock_name(code)
    print(f"Stock: {name} ({code})")
    print("\n=== 1. 东财公告 ===")
    ann = get_announcements(code, max_pages=1, page_size=5)
    for a in ann[:5]:
        print(f"  {a['date']} | {a['title'][:60]} | {a['art_code']}")
    print("\n=== 2. 公告全文 ===")
    if ann:
        txt = get_announcement_text(ann[0]["art_code"])
        print(f"  chars={len(txt)} | {txt[:120]}")
    print("\n=== 3. 新浪新闻 ===")
    news = get_sina_news(code, max_pages=1)
    for n in news[:5]:
        print(f"  {n['date']} | {n['title'][:60]}")
    print("\n=== 4. Bing搜索 ===")
    sr = search_for_signal(name, code, "2025-04-10", "valley")
    for s in sr[:6]:
        print(f"  {s['title'][:60]} | {s['url'][:70]}")
