#!/usr/bin/env python3
"""1 時間ごとの発電量（発電量グラフのページのいちばん上）。pcs_watch.py が 30 分ごとに呼ぶ。

みえるーぷからは「今日のここまでの合計（kWh・円）」しか取れないので、30 分ごとの合計を記録し、
毎時 0 分の値どうしの差を、その 1 時間の発電量とする（例: 10 時台 = 11:00 の合計 − 10:00 の合計）。
記録の時刻がずれているときは、前後の記録から直線で割り振る。
日射量の線は Open-Meteo の気象データ（府馬あたり・1 時間ごと）。発電所の日射計の値ではない。

  ~/archive/hourly/YYYY-MM-DD.json         記録（{"samples": [["HH:MM", kWh], …], "kwh", "yen", "irr"}）
  /var/www/html/solar/hourly/YYYYMMDD.json 画面用（{"date", "updated", "hours", "kwh_h", "irr_h", "kwh", "yen", "partial"}）
  /var/www/html/solar/hourly/index.json    ある日の一覧
"""
import json, os, urllib.parse, urllib.request
from datetime import datetime, timedelta

HOME = os.path.expanduser("~")
ARCH = os.path.join(HOME, "archive/hourly")
OUT = "/var/www/html/solar/hourly"
HOURS = list(range(4, 21))          # 4 時台〜20 時台
KEEP_DAYS = 400
WEATHER_LAT, WEATHER_LON = 35.79, 140.57   # 日報の天気と同じ（府馬あたり）


def _mins(hm):
    h, m = map(int, hm.split(":"))
    return h * 60 + m


def cum_at(samples, t):
    """t 分（0 時から）の時点の合計 kWh。記録の範囲の外は None（最初の記録より前で、それが 0 なら 0）。"""
    pts = sorted((_mins(hm), v) for hm, v in samples)
    if not pts:
        return None
    if t == pts[0][0]:
        return pts[0][1]
    if t < pts[0][0]:
        return 0.0 if pts[0][1] == 0 else None        # 最初の記録が 0 なら、それより前も 0
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0) if t1 > t0 else v1
    return None


def hourly(samples, now_min=None):
    """HOURS の各時台の発電量 [kWh or None] と、途中の時台（今の時間）の番号。"""
    last = max((_mins(hm) for hm, _ in samples), default=None)
    out, partial = [], None
    for h in HOURS:
        a, b = cum_at(samples, h * 60), cum_at(samples, (h + 1) * 60)
        if a is not None and b is None and last is not None and h * 60 <= last < (h + 1) * 60:
            b = cum_at(samples, last)                 # 今の時間: ここまでの分
            partial = h
        out.append(round(max(0.0, b - a), 2) if a is not None and b is not None else None)
    return out, partial


def fetch_irr(day):
    """Open-Meteo の 1 時間ごとの日射量（W/m²）{時: 値}。取れなければ {}。"""
    q = urllib.parse.urlencode({"latitude": WEATHER_LAT, "longitude": WEATHER_LON, "timezone": "Asia/Tokyo",
                                "hourly": "shortwave_radiation", "start_date": day, "end_date": day})
    try:
        with urllib.request.urlopen(f"https://api.open-meteo.com/v1/forecast?{q}", timeout=20) as r:
            d = json.load(r)["hourly"]
        # Open-Meteo の値は「その時刻までの 1 時間の平均」。10 時台（10:00〜11:00）は 11:00 の値
        return {int(t[11:13]) - 1: v for t, v in zip(d["time"], d["shortwave_radiation"]) if v is not None}
    except Exception:
        return {}


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def record(now, kwh, yen=None, arch=ARCH, out=OUT, irr=None):
    """今日のここまでの合計を記録し、画面用の JSON を書く。"""
    day = now.date().isoformat()
    path = os.path.join(arch, f"{day}.json")
    d = _load(path, {"samples": []})
    hm = now.strftime("%H:%M")
    d["samples"] = [s for s in d["samples"] if s[0] != hm] + [[hm, round(kwh, 2)]]
    d["samples"].sort()
    d["kwh"], d["yen"] = round(kwh, 2), yen
    if irr is None and (not d.get("irr") or now.minute < 30):          # 日射量は 1 時間に 1 回取り直す
        irr = fetch_irr(day) or None
    if irr:
        d["irr"] = {str(k): v for k, v in irr.items()}
    _write(path, d)
    kwh_h, partial = hourly(d["samples"])
    ir = d.get("irr") or {}
    page = {"date": day, "updated": now.strftime("%Y-%m-%d %H:%M"), "hours": HOURS, "kwh_h": kwh_h,
            "irr_h": [ir.get(str(h)) for h in HOURS], "kwh": d["kwh"], "yen": yen, "partial": partial}
    _write(os.path.join(out, now.strftime("%Y%m%d") + ".json"), page)
    write_index(now, out)
    return page


def write_index(now, out=OUT):
    limit = (now - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    days = []
    for n in sorted(os.listdir(out)) if os.path.isdir(out) else []:
        if len(n) == 13 and n.endswith(".json") and n[:8].isdigit():
            if n[:8] < limit:
                os.remove(os.path.join(out, n))
            else:
                days.append(n[:8])
    _write(os.path.join(out, "index.json"), {"days": days, "updated": now.strftime("%Y-%m-%d %H:%M")})


if __name__ == "__main__":
    import sys
    if "--test" in sys.argv:
        s = [["08:00", 0.4], ["08:30", 1.1], ["09:00", 2.0], ["10:00", 5.5], ["10:30", 7.4]]
        print(hourly(s))
