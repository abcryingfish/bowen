# -*- coding: utf-8 -*-
"""
proxy_search.py — 绕过 web_search(DDG直连失败) 的联网检索与正文抓取工具。

适用：当前网络出口连不上 duckduckgo.com/brave (超时)，导致 OpenClaw 内置
web_search 工具报 fetch failed。本模块通过【本地代理】直连 DDG / cn.bing /
目标站正文，达到等价联网效果。供本机 agent / 后续会话 / Codex 复用。

依赖：仅 pip 标准库 requests（已装）。不需外部服务 key。
代理：默认 127.0.0.1:7897（Clash 类），可用 PROXY 参数覆盖；可传空走直连。

用法示例：
    import sys; sys.path.insert(0, r'C:\\Users\\Administrator\\Desktop\\python_venv\\common_utils\\proxy_search')
    from proxy_search import ddg_search, bing_search_rss, fetch_body

    results = ddg_search("2025 黄金 上涨 原因", n=8)
    for r in results: print(r['title'], r['url'])
    text = fetch_body(results[0]['url'])   # 返回清洗后的正文 UTF-8 str

注意：
    1) DDG html 端点在快速连发时会被限流返回 0 —— 单次别连发太多查询，
       每条之间 sleep ≥5~7s；用 ddg_search(sleep_between=…) 由调用方控制节奏
       更稳。
    2) 新浪等站返回 GBK/GB2312：务必用 r.encoding = r.apparent_encoding 再取
       .text，否则中文变乱码（本项目已踩坑）。
    3) 本项目证据契约：检索标题不应直接当事实，需打开正文核验 (fetch_body)；
       正文要按发布方/URL/日期/正文存档，勿用搜索摘要顶替。
"""
import os
import re
import time
import json
import requests
import urllib3
from urllib3.exceptions import InsecureRequestWarning

urllib3.disable_warnings(InsecureRequestWarning)  # 本地代理 MITM 关证书告警

# ---- 默认代理（本机 Clash 等）。传 PROXY=None 可走直连 ----
DEFAULT_PROXY = "http://127.0.0.1:7897"
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "Chrome/125 Safari/537.36")


class Session:
    def __init__(self, proxy: str | None = DEFAULT_PROXY):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = DEFAULT_UA
        if proxy:
            self.s.proxies.update({"http": proxy, "https": proxy})

    # ---------- 检索 ----------
    def ddg(self, query: str, n: int = 8, retries: int = 4, cool: float = 0.0):
        """DuckDuckGo html 检索，返回 [{title,url,snippet}]。含退避重试。"""
        from urllib.parse import quote_plus, unquote
        url = "https://duckduckgo.com/html/?q=" + quote_plus(query)
        html = None
        for i in range(retries):
            try:
                r = self.s.get(url, timeout=20)
                if r.status_code == 200 and len(r.text) > 2000:
                    html = r.text
                    break
            except Exception:
                r = None
            time.sleep(6 + i * 3)
        if cool:
            time.sleep(cool)
        if not html:
            return []
        results = []
        for b in re.split(r'<div class="[^"]*result[^"]*"', html)[1:]:
            m = re.search(r'result__a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
            ms = re.search(r'result__snippet[^>]*>(.*?)</a>', b, re.S)
            if not m:
                continue
            u = m.group(1)
            mm = re.search(r'uddg=([^&]+)', u)
            if mm:
                try:
                    u = unquote(mm.group(1))
                except Exception:
                    pass
            if "duckduckgo.com/y.js" in u:
                continue
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            snip = re.sub(r"<[^>]+>", "", ms.group(1)).strip() if ms else ""
            results.append({"title": title, "url": u, "snippet": snip})
            if len(results) >= n:
                break
        return results

    def bing_rss(self, query: str, n: int = 8):
        """Bing RSS(format=rss) 检索，返回 [{title,url,snippet}]。国内可通。"""
        import xml.etree.ElementTree as ET
        from urllib.parse import quote_plus
        url = "https://www.bing.com/search?format=rss&q=" + quote_plus(query)
        try:
            r = self.s.get(url, timeout=20)
        except Exception:
            return []
        if r.status_code != 200:
            return []
        out = []
        try:
            root = ET.fromstring(r.text)
        except Exception:
            return []
        for it in root.iter("item"):
            def g(t):
                el = it.find(t)
                return el.text or "" if el is not None and el.text else ""
            out.append({"title": g("title").strip(),
                        "url": g("link").strip(),
                        "snippet": re.sub(r"<[^>]+>", "", g("description")).strip()})
            if len(out) >= n:
                break
        return out

    # ---------- 正文 ----------
    def fetch(self, url: str, timeout: int = 25):
        """带编码识别的 GET，返回 responses.Response（.encoding 已校正）。"""
        r = self.s.get(url, timeout=timeout)
        r.encoding = r.apparent_encoding or "utf-8"  # GBK 源必须校正，否则乱码
        return r

    @staticmethod
    def clean_html(h: str) -> str:
        """HTML -> 纯文本（去 script/style/标签/多余空白）。"""
        h = re.sub(r"<script[\s\S]*?</script>", " ", h)
        h = re.sub(r"<style[\s\S]*?</style>", " ", h)
        h = re.sub(r"<[^>]+>", " ", h)
        h = re.sub(r"&#\d+;", " ", h)
        h = re.sub(r"&nbsp;?", " ", h)
        h = re.sub(r"[\t ]+", " ", h)
        h = re.sub(r"\n\s*\n+", "\n", h)
        return h.strip()

    def fetch_body(self, url: str, timeout: int = 25):
        """取正文纯文本（无 tags）。正文读取失败返回空串。"""
        try:
            r = self.fetch(url, timeout=timeout)
        except Exception:
            return ""
        return self.clean_html(r.text)


def main():
    # quick self-test via proxy
    s = Session()
    print("proxy:", DEFAULT_PROXY)
    for q in ["2025 黄金 全年 上涨 原因 央行购金", "china central bank gold buying 2026"]:
        r = s.ddg(q, 4)
        print("Q:", q, "->", len(r), "results")
        for x in r[:3]:
            print("   -", x["title"][:60])
        time.sleep(6)


if __name__ == "__main__":
    main()
