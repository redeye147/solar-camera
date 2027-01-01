#!/usr/bin/env python3
"""1 時間ごとの発電量（発電量グラフのページのいちばん上）。pcs_watch.py が 30 分ごとに呼ぶ。

みえるーぷの CSV（type=hour）から、その日の 1 時間ごとの発電量・金額・日射量（発電所の日射計）を取り、
画面用の JSON を書く。「7 時」は 7:00〜8:00 の分（みえるーぷのグラフと同じ）。

  /var/www/html/solar/hourly/YYYYMMDD.json  {"date", "updated", "hours", "kwh_h", "yen_h", "irr_h", "kwh", "yen", "partial"}
  /var/www/html/solar/hourly/index.json     ある日の一覧（400 日分）

  python3 power_hourly.py                今日の分を書く
  python3 power_hourly.py --backfill 30  過去 30 日のうち、まだ無い日を書く
"""
import json, os, sys, time
from datetime import datetime, timedelta

OUT = "/var/www/html/solar/hourly"
HOURS = list(range(4, 21))          # 4 時台〜20 時台
KEEP_DAYS = 400


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def build(day, rows, now):
    """みえるーぷの 1 時間ごとの行 → 画面用の dict。"""
    by = {r["hour"]: r for r in rows}
    today = day == now.date()

    def col(k):
        out = []
        for h in HOURS:
            r = by.get(h)
            # 今日のまだ来ていない時間は、みえるーぷが 0 を返すので「無し」にする
            out.append(None if r is None or r.get(k) is None or (today and h > now.hour) else r[k])
        return out
    kwh = sum(r["kwh"] or 0 for r in rows)
    yen = sum(r["yen"] or 0 for r in rows)
    return {"date": day.isoformat(), "updated": now.strftime("%Y-%m-%d %H:%M"), "hours": HOURS,
            "kwh_h": col("kwh"), "yen_h": col("yen"), "irr_h": col("irr"),
            "kwh": round(kwh, 2), "yen": round(yen),
            "partial": now.hour if today and now.hour in HOURS else None}


def save_day(m, day, now, out=OUT):
    page = build(day, m.hours(day), now)
    _write(os.path.join(out, day.strftime("%Y%m%d") + ".json"), page)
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


def update(m, now, out=OUT):
    """今日の分を書く。昨日の分が途中のままなら、最後まで書き直す。"""
    page = save_day(m, now.date(), now, out)
    y = now.date() - timedelta(days=1)
    try:
        with open(os.path.join(out, y.strftime("%Y%m%d") + ".json"), encoding="utf-8") as f:
            stale = json.load(f).get("partial") is not None
    except (OSError, ValueError):
        stale = True
    if stale:
        save_day(m, y, now, out)
    write_index(now, out)
    return page


def backfill(m, days, now, out=OUT, limit=None):
    """過去 days 日のうち、まだ無い日を新しい順に書く（limit 日まで）。"""
    n = 0
    for i in range(1, min(days, KEEP_DAYS) + 1):
        if limit is not None and n >= limit:
            break
        d = now.date() - timedelta(days=i)
        if not os.path.exists(os.path.join(out, d.strftime("%Y%m%d") + ".json")):
            save_day(m, d, now, out)
            n += 1
            time.sleep(0.5)                    # みえるーぷに続けて負担をかけない
    write_index(now, out)
    return n


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from mieloop import Mieloop
    now = datetime.now()
    m = Mieloop()
    if "--backfill" in sys.argv:
        k = int(sys.argv[sys.argv.index("--backfill") + 1])
        print(f"1 時間ごとの発電量: 過去 {k} 日のうち {backfill(m, k, now)} 日分を書きました")
    else:
        p = update(m, now)
        print(f"1 時間ごとの発電量: {p['date']} 合計 {p['kwh']:g}kWh・{p['yen']}円")
