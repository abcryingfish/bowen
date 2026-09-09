#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""采集农业农村部可公开读取的生猪周报，作为时间线来源候选。"""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
import requests
from bs4 import BeautifulSoup

URLS=[
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202608/t20260803_6486420.htm',
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202608/t20260810_6486557.htm',
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202608/t20260817_6486720.htm',
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202608/t20260824_6486943.htm',
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202607/t20260713_6485742.htm',
 'https://www.moa.gov.cn/ztzl/szcpxx/scxxfb/202607/t20260720_6485934.htm',
]
OUT=Path('outputs/pork_research_staging_20260831_weekly.json')
def main():
 rows=[]
 for url in URLS:
  r=requests.get(url,headers={'User-Agent':'Mozilla/5.0'},timeout=30); r.raise_for_status(); r.encoding='utf-8'
  soup=BeautifulSoup(r.text,'html.parser'); text=' '.join(soup.get_text(' ',strip=True).split())
  title=soup.title.get_text(strip=True) if soup.title else url
  m=re.search(r'发布时间：?(\d{4}年\d{1,2}月\d{1,2}日)',text)
  date=m.group(1).replace('年','-').replace('月','-').replace('日','') if m else re.search(r'/2026(\d{2})/t(2026\d{4})_',url).group(2)
  marker='据农业农村部'
  start=text.find(marker); excerpt=text[start:start+850] if start>=0 else text[:850]
  rows.append({'title':title,'publisher':'农业农村部市场与信息化司、畜牧兽医局','published_at':date+'T00:00:00+08:00','url':url,'content':excerpt,'summary':excerpt[:300],'event_type':'hog_price_weekly','target_ids':['sector:ths:pork'],'access_level':'full_text','source_reliability':'official_full_text','content_hash':'sha256:'+hashlib.sha256(excerpt.encode()).hexdigest(),'duplicate_corroboration_skipped':[]})
 OUT.write_text(json.dumps({'news':rows,'collection_status':'partial_timeline','source_count':len(rows)},ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps({'count':len(rows),'output':str(OUT)},ensure_ascii=False))
if __name__=='__main__': main()
