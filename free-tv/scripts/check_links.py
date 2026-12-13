#!/usr/bin/env python3
"""每週檢查 sites.json 裡每個網站是否還活著，結果寫入 status.json。"""
import json, urllib.request, urllib.error, datetime, pathlib

root = pathlib.Path(__file__).resolve().parent.parent
data = json.loads((root / "sites.json").read_text(encoding="utf-8"))
status = {"checked_at": datetime.date.today().isoformat(), "sites": {}}

for cat in data["categories"]:
    for site in cat["sites"]:
        url = site["url"]
        ok = False
        try:
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                ok = r.status < 400
        except urllib.error.HTTPError as e:
            ok = e.code in (401, 403, 405)  # 站活著，只是擋機器人
        except Exception:
            ok = False
        status["sites"][url] = {"ok": ok}
        print(url, "OK" if ok else "DOWN")

(root / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
