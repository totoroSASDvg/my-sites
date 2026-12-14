#!/usr/bin/env python3
"""抓證交所公開資料，輸出 taiwan-market/data.json（純標準庫，GitHub Actions 可跑）。
抓不到的欄位留 null，不編造。"""
import json, os, re, urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))
H = {"User-Agent": "Mozilla/5.0 (compatible; my-sites-market/1.0)"}
OUT = os.path.join(os.path.dirname(__file__), "..", "data.json")


def get_json(url):
    req = urllib.request.Request(url, headers=H)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def num(s):
    try:
        return float(str(s).replace(",", "").replace("+", "").strip())
    except Exception:
        return None


def mis_quotes():
    codes = "tse_t00.tw|otc_o00.tw|tse_2330.tw|tse_0050.tw"
    d = get_json("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch="
                 + urllib.parse.quote(codes, safe="|") + "&json=1&delay=0")
    out = {}
    for m in d.get("msgArray", []):
        z, y = num(m.get("z")), num(m.get("y"))
        if z is None:
            z = y
        out[m.get("c")] = {
            "name": m.get("n"), "price": z, "prev_close": y,
            "change": round(z - y, 2) if z is not None and y else None,
            "change_pct": round((z - y) / y * 100, 2) if z is not None and y else None,
            "open": num(m.get("o")), "high": num(m.get("h")), "low": num(m.get("l")),
            "date": m.get("d"), "time": m.get("t"),
        }
    return out


def latest_trading_day(fetch):
    """往回找最近一個有資料的交易日，fetch(date_str) 回傳 dict 或 None。"""
    day = datetime.now(TPE).date()
    for _ in range(10):
        ds = day.strftime("%Y%m%d")
        try:
            r = fetch(ds)
        except Exception:
            r = None
        if r:
            return ds, r
        day -= timedelta(days=1)
    return None, None


def institutions(ds):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?dayDate={ds}&type=day&response=json")
    if d.get("stat") != "OK" or not d.get("data"):
        return None
    rows = {r[0]: num(r[3]) for r in d["data"]}
    def pick(*keys):
        vals = [rows[k] for k in keys if rows.get(k) is not None]
        return sum(vals) if vals else None
    return {
        "foreign": pick("外資及陸資(不含外資自營商)", "外資自營商"),
        "trust": pick("投信"),
        "dealer": pick("自營商(自行買賣)", "自營商(避險)"),
        "total": pick("合計"),
    }


def breadth_and_prices(ds):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ds}&type=ALLBUT0999&response=json")
    if d.get("stat") != "OK":
        return None
    breadth, turnover, prices = None, None, {}
    for t in d.get("tables", []):
        title = t.get("title") or ""
        if title == "漲跌證券數合計":
            b = {}
            for r in t.get("data", []):
                m = re.match(r"([\d,]+)\(([\d,]+)\)", r[2])
                if m:
                    b[r[0]] = {"count": int(m.group(1).replace(",", "")),
                               "limit": int(m.group(2).replace(",", ""))}
            breadth = b or None
        elif "大盤統計資訊" in title:
            for r in t.get("data", []):
                if r[0].startswith("1."):
                    turnover = num(r[1])
        elif "每日收盤行情" in title:
            for r in t.get("data", []):
                prices[r[0].strip()] = {"name": r[1].strip(), "close": num(r[8]),
                                        "volume": num(r[2])}
    if breadth is None and not prices:
        return None
    return {"breadth": breadth, "turnover": turnover, "prices": prices}


def t86(ds):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ds}&selectType=ALLBUT0999&response=json")
    if d.get("stat") != "OK" or not d.get("data"):
        return None
    out = {}
    for r in d["data"]:
        out[r[0].strip()] = {"name": r[1].strip(), "foreign": num(r[4]) or 0,
                             "trust": num(r[10]) or 0}
    return out


def t86_days(n=5):
    days, day = [], datetime.now(TPE).date()
    while len(days) < n and (datetime.now(TPE).date() - day).days < 14:
        try:
            r = t86(day.strftime("%Y%m%d"))
        except Exception:
            r = None
        if r:
            days.append((day.strftime("%Y-%m-%d"), r))
        day -= timedelta(days=1)
    return days


def aggregate(days):
    agg = {}
    for date, rows in days:  # 新到舊
        for code, v in rows.items():
            if code.startswith("00") or not code[:1].isdigit():
                continue
            a = agg.setdefault(code, {"name": v["name"], "trust_days": 0, "trust_sum": 0,
                                      "foreign_sum": 0, "both_days": 0, "streak": 0,
                                      "streak_alive": True, "sell_days": 0,
                                      "both_sell_days": 0, "sell_streak": 0,
                                      "sell_streak_alive": True})
            if v["trust"] > 0:
                a["trust_days"] += 1
                if a["streak_alive"]:
                    a["streak"] += 1
            else:
                a["streak_alive"] = False
            if v["trust"] < 0:
                a["sell_days"] += 1
                if a["sell_streak_alive"]:
                    a["sell_streak"] += 1
            else:
                a["sell_streak_alive"] = False
            if v["trust"] > 0 and v["foreign"] > 0:
                a["both_days"] += 1
            if v["trust"] < 0 and v["foreign"] < 0:
                a["both_sell_days"] += 1
            a["trust_sum"] += v["trust"]
            a["foreign_sum"] += v["foreign"]
    return agg


def screen(prices, days=None):
    """簡化技籌評分：近 5 個交易日投信連買/認養、土洋同買。分點集中度公開資料取不到，以法人累計近似。"""
    days = days if days is not None else t86_days()
    if len(days) < 3:
        return None
    agg = aggregate(days)
    picks = []
    for code, a in agg.items():
        if a["trust_days"] < 3 or a["trust_sum"] <= 0:
            continue
        score = a["trust_days"] * 10 + a["streak"] * 6 + a["both_days"] * 8
        score += min(20, a["trust_sum"] / 500000)  # 投信累計買超張數加權，上限 20
        signals = [f"投信近{len(days)}日買超{a['trust_days']}天"]
        if a["streak"] >= 3:
            signals.append(f"投信連買{a['streak']}天（認養）")
        if a["both_days"] >= 2:
            signals.append(f"土洋同買{a['both_days']}天")
        p = (prices or {}).get(code, {})
        picks.append({"code": code, "name": a["name"], "score": min(100, round(score)),
                      "close": p.get("close"), "signals": signals,
                      "trust_lots_5d": round(a["trust_sum"] / 1000),
                      "foreign_lots_5d": round(a["foreign_sum"] / 1000)})
    picks.sort(key=lambda x: -x["score"])
    return {"as_of": days[0][0], "days": len(days), "picks": picks[:12],
            "note": "簡化版技籌評分：投信連買/認養＋土洋同買＋法人累計買超；分點集中度公開資料取不到，以法人累計近似。非投資建議。"}


def yahoo_closes(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?range=6mo&interval=1d")
    d = get_json(url)
    return [c for c in d["chart"]["result"][0]["indicators"]["quote"][0]["close"] if c]


def short_screen(prices, days=None):
    """空方技籌評分（無聊詹邏輯反向）：投信連賣/棄養、土洋同賣、法人累計賣超，
    再對前段候選查跌破月線/季線與相對弱勢。分點集中度取不到，以法人累計賣超近似。"""
    days = days if days is not None else t86_days()
    if len(days) < 3:
        return None
    agg = aggregate(days)
    cands = []
    for code, a in agg.items():
        if a["sell_days"] < 3 or a["trust_sum"] >= 0:
            continue
        score = a["sell_days"] * 6 + a["sell_streak"] * 3 + a["both_sell_days"] * 5
        score += min(12, abs(a["trust_sum"]) / 1500000)
        signals = [f"投信近{len(days)}日賣超{a['sell_days']}天"]
        if a["sell_streak"] >= 3:
            signals.append(f"投信連賣{a['sell_streak']}天（棄養）")
        if a["both_sell_days"] >= 2:
            signals.append(f"土洋同賣{a['both_sell_days']}天")
        p = (prices or {}).get(code, {})
        cands.append({"code": code, "name": a["name"], "score": round(score),
                      "close": p.get("close"), "signals": signals,
                      "trust_lots_5d": round(a["trust_sum"] / 1000),
                      "foreign_lots_5d": round(a["foreign_sum"] / 1000)})
    cands.sort(key=lambda x: -x["score"])
    # 技術面確認：只查籌碼分前 25 名的 Yahoo 日線，避免逐檔全查太慢
    try:
        idx = yahoo_closes("^TWII")
        idx_ret5 = (idx[-1] / idx[-6] - 1) * 100 if len(idx) >= 6 else None
    except Exception:
        idx_ret5 = None
    for c in cands[:25]:
        try:
            closes = yahoo_closes(c["code"] + ".TW")
        except Exception:
            continue
        if len(closes) < 20:
            continue
        last = closes[-1]
        ma20 = sum(closes[-20:]) / 20
        if last < ma20:
            c["score"] += 6
            c["signals"].append("跌破月線")
        if len(closes) >= 60 and last < sum(closes[-60:]) / 60:
            c["score"] += 5
            c["signals"].append("跌破季線")
        if idx_ret5 is not None and len(closes) >= 6:
            ret5 = (closes[-1] / closes[-6] - 1) * 100
            if ret5 < idx_ret5 - 2:
                c["score"] += 4
                c["signals"].append(f"相對弱勢（5日{ret5:.1f}% vs 大盤{idx_ret5:.1f}%）")
    for c in cands:
        c["score"] = min(100, c["score"])
    cands.sort(key=lambda x: -x["score"])
    return {"as_of": days[0][0], "days": len(days), "picks": cands[:12],
            "note": "空方觀察：投信連賣/棄養＋土洋同賣＋法人累計賣超，技術面跌破月線/季線與相對弱勢加分；分點集中度公開資料取不到，以法人累計賣超近似。用於避開接刀、觀察棄養末端，非投資建議、非放空建議。"}


def yahoo_mas(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?range=6mo&interval=1d")
    d = get_json(url)
    closes = [c for c in d["chart"]["result"][0]["indicators"]["quote"][0]["close"] if c]
    def ma(n):
        return round(sum(closes[-n:]) / n, 2) if len(closes) >= n else None
    return {"ma5": ma(5), "ma20": ma(20), "ma60": ma(60), "last_close": closes[-1] if closes else None}


def main():
    now = datetime.now(TPE)
    data = {"updated_at": now.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "Asia/Taipei",
            "source": "臺灣證券交易所公開資料（mis.twse.com.tw / twse.com.tw），均線由 Yahoo 日線計算"}
    try:
        q = mis_quotes()
    except Exception:
        q = {}
    data["taiex"] = q.get("t00")
    data["otc"] = q.get("o00")
    data["tsmc"] = q.get("2330")
    data["etf0050"] = q.get("0050")
    ds, inst = latest_trading_day(institutions)
    data["institutions"] = inst
    data["institutions_date"] = f"{ds[:4]}-{ds[4:6]}-{ds[6:]}" if ds else None
    ds2, bp = latest_trading_day(breadth_and_prices)
    data["breadth"] = bp["breadth"] if bp else None
    data["turnover"] = bp["turnover"] if bp else None
    data["breadth_date"] = f"{ds2[:4]}-{ds2[4:6]}-{ds2[6:]}" if ds2 else None
    for key, sym in [("taiex_ma", "^TWII"), ("tsmc_ma", "2330.TW")]:
        try:
            data[key] = yahoo_mas(sym)
        except Exception:
            data[key] = None
    try:
        days = t86_days()
        data["screen"] = screen(bp["prices"] if bp else {}, days)
        data["short_screen"] = short_screen(bp["prices"] if bp else {}, days)
    except Exception:
        data["screen"] = None
        data["short_screen"] = None
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", OUT, data["updated_at"],
          "taiex", (data["taiex"] or {}).get("price"),
          "picks", len((data["screen"] or {}).get("picks", [])),
          "short_picks", len((data["short_screen"] or {}).get("picks", [])))


if __name__ == "__main__":
    main()
