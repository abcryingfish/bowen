#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从中国养猪网公开首页采集猪肉/饲料行业文章正文候选。"""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

HOME='https://zhuwang.com.cn/'
OUT=Path('outputs/industry_media_timeline_20260831.json')
KEYS=('猪价','猪肉','生猪','猪周期','饲料','玉米','豆粕','养殖','产能','成本')
def clean(s): return ' '.join(s.split())
def main():
 r=requests.get(HOME,headers={'User-Agent':'Mozilla/5.0'},timeout=30); r.raise_for_status(); r.encoding='utf-8'
 soup=BeautifulSoup(r.text,'html.parser'); links=[]; seen=set()
 for a in soup.select('a[href]'):
  title=clean(a.get_text(' ',strip=True)); u=urljoin(HOME,a['href'])
  if not title or u in seen or not any(k in title for k in KEYS): continue
  if not re.search(r'/2025\d{4}/|/2026\d{4}/',u): continue
  seen.add(u); links.append((title,u))
 rows=[]
 for title,url in links[:40]:
  try:
   q=requests.get(url,headers={'User-Agent':'Mozilla/5.0'},timeout=30); q.raise_for_status(); q.encoding='utf-8'; s=BeautifulSoup(q.text,'html.parser'); text=clean(s.get_text(' ',strip=True));
   pos=text.find('正文'); excerpt=text[pos:pos+1600] if pos>=0 else text[:1600]
   dm=re.search(r'(202[56]-\d{2}-\d{2})\s*(\d{2}:\d{2}:\d{2})',text)
   date=(dm.group(1)+'T'+dm.group(2)+'+08:00') if dm else re.search(r'/2026(\d{2})/(\d{6})/',url).group(2) if re.search(r'/2026(\d{2})/(\d{6})/',url) else '2026-08-31T00:00:00+08:00'
   event='feed_price_weekly' if any(k in title for k in ('饲料','玉米','豆粕')) else 'hog_industry_analysis'
   targets=['sector:ths:livestock_feed'] if event=='feed_price_weekly' else ['sector:ths:pork']
   rows.append({'title':title,'publisher':'中国养猪网','published_at':date,'url':url,'content':excerpt,'summary':excerpt[:400],'event_type':event,'target_ids':targets,'access_level':'full_text','source_reliability':'industry_media','content_hash':'sha256:'+hashlib.sha256(excerpt.encode()).hexdigest(),'duplicate_corroboration_skipped':[]})
  except Exception as exc: print('skip',url,exc)
 OUT.write_text(json.dumps({'news':rows,'collection_status':'industry_media_timeline','source_count':len(rows)},ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps({'count':len(rows),'output':str(OUT)},ensure_ascii=False))
if __name__=='__main__': main()
