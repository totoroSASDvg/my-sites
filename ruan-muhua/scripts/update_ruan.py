#!/usr/bin/env python3
"""自動抓取阮慕驊最新公開觀點（Google News RSS），新文章追加進 data.json。"""
import json, pathlib, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

root = pathlib.Path(__file__).resolve().parent.parent
data_path = root / "data.json"
data = json.loads(data_path.read_text(encoding="utf-8"))
entries = data.setdefault("entries", [])
seen_urls = {e.get("url") for e in entries}
seen_titles = {e.get("title", "")[:30] for e in entries}

q = urllib.parse.quote("阮慕驊 when:3d")
url = f"https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
xml = urllib.request.urlopen(req, timeout=30).read()
feed = ET.fromstring(xml)

added = 0
per_date = {}
items = list(feed.iter("item"))
# 優先保留主要財經媒體，避免同一則新聞被十幾家轉載洗版
priority = ["今周刊", "風傳媒", "中央社", "經濟日報", "工商時報", "聯合新聞網", "民視", "東森", "三立", "ETtoday", "太報"]
def rank(it):
    src = it.findtext("source") or ""
    for i, name in enumerate(priority):
        if name in src:
            return i
    return len(priority)
items.sort(key=rank)
for item in items:
    title = (item.findtext("title") or "").strip()
    link = (item.findtext("link") or "").strip()
    source = (item.findtext("source") or "新聞").strip()
    pub = item.findtext("pubDate") or ""
    try:
        date = parsedate_to_datetime(pub).astimezone().strftime("%Y-%m-%d")
    except Exception:
        continue
    # 標題通常是「標題 - 媒體名」，去掉媒體後綴
    clean = title.rsplit(" - ", 1)[0].strip() if " - " in title else title
    if not clean or link in seen_urls or clean[:30] in seen_titles:
        continue
    if "阮慕驊" not in clean and "阮慕驊" not in title:
        continue
    if "討論牆" in clean or per_date.get(date, 0) >= 5:
        continue
    per_date[date] = per_date.get(date, 0) + 1
    entries.append({
        "date": date,
        "title": clean,
        "source": source + "（自動抓取）",
        "url": link,
        "stance": "自動抓取",
        "summary": "自動抓取的新聞標題，點連結看原文。重大觀點變化由球球判讀後補上摘要。",
        "key_levels": [],
        "holdings_action": "未公開",
    })
    seen_urls.add(link)
    seen_titles.add(clean[:30])
    added += 1
    print("新增", date, clean)

entries.sort(key=lambda e: e.get("date", ""))
data_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"完成，新增 {added} 筆，共 {len(entries)} 筆")
