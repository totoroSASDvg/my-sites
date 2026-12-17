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
            # 盤中該 tick 無成交時 z 為 "-"，改用最佳買賣價中點，
            # 不要誤用昨收（會把跳空行情顯示成平盤）。
            bid = num(str(m.get("b") or "").split("_")[0])
            ask = num(str(m.get("a") or "").split("_")[0])
            if bid is not None and ask is not None:
                z = round((bid + ask) / 2, 2)
            elif bid is not None:
                z = bid
            elif ask is not None:
                z = ask
            else:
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
                close, diff = num(r[8]), num(r[10])
                sign = -1 if "green" in str(r[9]) else 1
                prev = close - sign * diff if close is not None and diff is not None else None
                prices[r[0].strip()] = {"name": r[1].strip(), "close": close,
                                        "volume": num(r[2]), "amount": num(r[4]),
                                        "change_pct": round(sign * diff / prev * 100, 2) if prev and diff is not None else None}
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
                      "close": p.get("close"), "change_pct": p.get("change_pct"), "signals": signals,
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
                      "close": p.get("close"), "change_pct": p.get("change_pct"), "signals": signals,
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



def sector_flow(ds):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ds}&type=IND&response=json")
    if d.get("stat") != "OK":
        return None
    rows = []
    for t in d.get("tables", []):
        if "價格指數(臺灣證券交易所)" in (t.get("title") or ""):
            for r in t.get("data", []):
                if r[0].endswith("類指數") and "塑膠化工" not in r[0] and "機電" not in r[0] and "水泥窯製" not in r[0]:
                    rows.append({"name": r[0].replace("類指數", ""), "change_pct": num(r[4])})
            break
    rows = [r for r in rows if r["change_pct"] is not None]
    rows.sort(key=lambda x: -x["change_pct"])
    return {"top": rows[:8], "bottom": rows[-5:][::-1]} if rows else None


def inst_rankings(ds, prices):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ds}&selectType=ALLBUT0999&response=json")
    if d.get("stat") != "OK" or not d.get("data"):
        return None
    rows = []
    for r in d["data"]:
        code = r[0].strip()
        if code.startswith("00") or not code[:1].isdigit():
            continue
        close = (prices or {}).get(code, {}).get("close")
        rows.append({"code": code, "name": r[1].strip(),
                     "foreign_lots": round(((num(r[4]) or 0) + (num(r[7]) or 0)) / 1000),
                     "trust_lots": round((num(r[10]) or 0) / 1000),
                     "foreign_yi": round(((num(r[4]) or 0) + (num(r[7]) or 0)) * close / 1e8, 1) if close else None,
                     "trust_yi": round((num(r[10]) or 0) * close / 1e8, 1) if close else None})
    def rank(key, reverse):
        rs = [r for r in rows if r[key] is not None]
        rs.sort(key=lambda x: x[key], reverse=reverse)
        return rs[:8]
    return {"foreign_buy": rank("foreign_yi", True), "foreign_sell": rank("foreign_yi", False),
            "trust_buy": rank("trust_yi", True), "trust_sell": rank("trust_yi", False)}


def divergence(ds, prices):
    """土洋對作：外資與投信方向相反的個股。金額以張數×收盤價估算（億），
    以雙方金額較小者（對作強度）排序，各取前 8。"""
    d = get_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ds}&selectType=ALLBUT0999&response=json")
    if d.get("stat") != "OK" or not d.get("data"):
        return None
    fb_ts, fs_tb = [], []
    for r in d["data"]:
        code = r[0].strip()
        if code.startswith("00") or not code[:1].isdigit():
            continue
        p = (prices or {}).get(code, {})
        close = p.get("close")
        if not close:
            continue
        f_shares = (num(r[4]) or 0) + (num(r[7]) or 0)  # 外資及陸資＋外資自營商
        t_shares = num(r[10]) or 0
        if f_shares == 0 or t_shares == 0 or (f_shares > 0) == (t_shares > 0):
            continue
        row = {"code": code, "name": r[1].strip(), "close": close,
               "change_pct": p.get("change_pct"),
               "foreign_yi": round(f_shares * close / 1e8, 1),
               "trust_yi": round(t_shares * close / 1e8, 1),
               "foreign_lots": round(f_shares / 1000),
               "trust_lots": round(t_shares / 1000)}
        row["strength_yi"] = round(min(abs(row["foreign_yi"]), abs(row["trust_yi"])), 1)
        (fb_ts if f_shares > 0 else fs_tb).append(row)
    for rows in (fb_ts, fs_tb):
        rows.sort(key=lambda x: -x["strength_yi"])
    return {"date": f"{ds[:4]}-{ds[4:6]}-{ds[6:]}",
            "foreign_buy_trust_sell": fb_ts[:8],
            "foreign_sell_trust_buy": fs_tb[:8],
            "note": "證交所三大法人買賣超日報（T86）；外資含外資自營商，金額以張數×收盤價估算，"
                    "以雙方金額較小者排序。投信賣超可能含 ETF 贖回被動賣壓，非全屬主動棄養。"}


def turnover_ranking(prices):
    rows = [{"code": c, "name": v["name"], "close": v.get("close"),
             "change_pct": v.get("change_pct"), "amount_yi": round(v["amount"] / 1e8, 1)}
            for c, v in (prices or {}).items()
            if v.get("amount") and not c.startswith("00") and c[:1].isdigit()]
    rows.sort(key=lambda x: -x["amount_yi"])
    return rows[:10] or None


def margin_info(ds):
    d = get_json(f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ds}&selectType=ALL&response=json")
    if d.get("stat") != "OK":
        return None
    for t in d.get("tables", []):
        if "信用交易統計" in (t.get("title") or ""):
            for r in t.get("data", []):
                if r[0].startswith("融資金額"):
                    prev, today = num(r[4]), num(r[5])  # 仟元
                    return {"balance_yi": round(today / 1e5, 1) if today else None,
                            "change_yi": round((today - prev) / 1e5, 1) if today and prev else None}
    return None


def futures_foreign(ds):
    """期交所三大法人台指期未平倉（CSV, Big5）。回傳外資淨未平倉口數與前一日變化。"""
    def fetch(day):
        url = ("https://www.taifex.com.tw/cht/3/futContractsDateDown?queryStartDate="
               + day.strftime("%Y/%m/%d") + "&queryEndDate=" + day.strftime("%Y/%m/%d")
               + "&commodityId=TXF")
        req = urllib.request.Request(url, headers=H)
        with urllib.request.urlopen(req, timeout=25) as r:
            text = r.read().decode("big5", "ignore")
        for line in text.splitlines()[1:]:
            cols = line.split(",")
            if len(cols) >= 14 and "外資" in cols[2]:
                return num(cols[13])  # 多空未平倉口數淨額
        return None
    day = datetime.strptime(ds, "%Y%m%d").date()
    cur = fetch(day)
    if cur is None:
        return None
    prev, d2 = None, day
    for _ in range(7):
        d2 -= timedelta(days=1)
        try:
            prev = fetch(d2)
        except Exception:
            prev = None
        if prev is not None:
            break
    return {"net_oi": int(cur), "change": int(cur - prev) if prev is not None else None,
            "prev_date": d2.strftime("%Y-%m-%d") if prev is not None else None}


def money_flow(ds, prices):
    flow = {"date": f"{ds[:4]}-{ds[4:6]}-{ds[6:]}",
            "note": "類股漲跌幅為證交所類指數；法人買賣超金額以張數×收盤價估算；成交值為證交所每日收盤行情。"}
    for key, fn in [("sectors", lambda: sector_flow(ds)),
                    ("inst_rank", lambda: inst_rankings(ds, prices)),
                    ("turnover_top", lambda: turnover_ranking(prices)),
                    ("futures", lambda: futures_foreign(ds))]:
        try:
            flow[key] = fn()
        except Exception:
            flow[key] = None
    mds, margin = latest_trading_day(margin_info)
    flow["margin"] = margin
    flow["margin_date"] = f"{mds[:4]}-{mds[4:6]}-{mds[6:]}" if mds else None
    return flow


def yahoo_mas(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?range=6mo&interval=1d")
    d = get_json(url)
    closes = [c for c in d["chart"]["result"][0]["indicators"]["quote"][0]["close"] if c]
    def ma(n):
        return round(sum(closes[-n:]) / n, 2) if len(closes) >= n else None
    return {"ma5": ma(5), "ma20": ma(20), "ma60": ma(60), "last_close": closes[-1] if closes else None}


def yahoo_bars(symbol, days=60):
    """Yahoo 日線 OHLC＋5/20/60 日均線，取最近 days 個交易日。"""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?range=6mo&interval=1d")
    d = get_json(url)
    res = d["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    bars = []
    for i, t in enumerate(ts):
        if q["close"][i] is None:
            continue
        bars.append({"date": datetime.fromtimestamp(t, TPE).strftime("%Y-%m-%d"),
                     "open": q["open"][i], "high": q["high"][i],
                     "low": q["low"][i], "close": q["close"][i]})
    closes = [b["close"] for b in bars]
    for i, b in enumerate(bars):
        for n in (5, 20, 60):
            b[f"ma{n}"] = round(sum(closes[i - n + 1:i + 1]) / n, 2) if i + 1 >= n else None
        for k in ("open", "high", "low", "close"):
            b[k] = round(b[k], 2) if b[k] is not None else None
    return bars[-days:]


def tech():
    out = {"note": "日線與均線由 Yahoo Finance 日線計算（^TWII、2330.TW）；"
                   "關鍵關卡為公開盤勢判讀價位，非預測。"}
    for key, sym, name, levels in [
            ("taiex", "^TWII", "加權指數",
             [{"value": 37759, "label": "跳空缺口上緣"},
              {"value": 36744, "label": "12/11 低點"},
              {"value": 36000, "label": "前波低點區"}]),
            ("tsmc", "2330.TW", "台積電 2330",
             [{"value": 2102, "label": "5日線附近（12/11）"},
              {"value": 2000, "label": "整數關卡"}])]:
        try:
            bars = yahoo_bars(sym)
        except Exception:
            bars = None
        out[key] = {"name": name, "bars": bars, "levels": levels} if bars else None
    if out["taiex"]:
        out["date"] = out["taiex"]["bars"][-1]["date"]
    return out if (out["taiex"] or out["tsmc"]) else None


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
    try:
        fds = ds2 or ds
        data["money_flow"] = money_flow(fds, bp["prices"] if bp else {}) if fds else None
    except Exception:
        data["money_flow"] = None
    try:
        fds = ds2 or ds
        data["divergence"] = divergence(fds, bp["prices"] if bp else {}) if fds else None
    except Exception:
        data["divergence"] = None
    try:
        data["tech"] = tech()
    except Exception:
        data["tech"] = None
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", OUT, data["updated_at"],
          "taiex", (data["taiex"] or {}).get("price"),
          "picks", len((data["screen"] or {}).get("picks", [])),
          "short_picks", len((data["short_screen"] or {}).get("picks", [])))


if __name__ == "__main__":
    main()
