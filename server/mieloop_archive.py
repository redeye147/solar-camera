#!/usr/bin/env python3
"""みえるーぷの日別データを ConoHa に CSV で保存する（ConoHa の cron: 15 20 * * *）。

みえるーぷの古いデータは消えていくため、手元に残しておく。

  mieloop_archive.py              直近 RECENT_DAYS 日分を取り直して保存（毎日）
  mieloop_archive.py --backfill   みえるーぷに残っている過去の分を、1年ずつさかのぼって保存
                                  （2年続けてデータが無ければ止める。初回に1回）
  mieloop_archive.py --chart      保存済みの CSV から、閲覧サイトのグラフ用データだけ作る

保存先: ~/archive/mieloop_daily.csv（日付順・同じ日は新しい値で上書き）
  date, kwh（発電量）, yen（金額換算）, irr（平均日射量 W/m2）, temp（平均気温）,
  pcs1_kwh, pcs2_kwh（PCS ごとの発電量）
※ 日射量は 2026-05-04 に日射計を付け直す前は値が小さい（README の保守記録）。
"""
import calendar, csv, json, os, sys
from datetime import date, datetime, timedelta
from mieloop import Mieloop

ARCHIVE = os.path.expanduser("~/archive/mieloop_daily.csv")
MONTHLY_JSON = "/var/www/html/solar/power_monthly.json"   # 閲覧サイトのグラフ（power.html）用
FIELDS = ["date", "kwh", "yen", "irr", "temp", "pcs1_kwh", "pcs2_kwh"]
IRR_FROM = "2026-05-04"                   # 日射計を付け直した日（それより前の日射量は使わない）
PCS_COLS = {"1": "pcs1_kwh", "2": "pcs2_kwh"}
RECENT_DAYS = 7          # 毎日取り直す日数（みえるーぷ側の後からの修正も反映する）
BACKFILL_MAX_YEARS = 20
HOURLY_PER_NIGHT = 60


def load():
    rows = {}
    if os.path.exists(ARCHIVE):
        with open(ARCHIVE, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows[r["date"]] = r
    return rows


def save(rows):
    os.makedirs(os.path.dirname(ARCHIVE), exist_ok=True)
    tmp = ARCHIVE + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for k in sorted(rows):
            w.writerow({c: rows[k].get(c, "") for c in FIELDS})
    os.replace(tmp, ARCHIVE)        # 途中で止まっても元のファイルを壊さない


def fmt(v):
    return "" if v is None else f"{v:g}"


def fetch(m, start, end):
    """start〜end の日別データ {"YYYY-MM-DD": {列: 値}}。"""
    out = {}
    for r in m.days(start, end):
        out[r["date"].isoformat()] = {"date": r["date"].isoformat(), "kwh": fmt(r["kwh"]),
                                      "yen": fmt(r["yen"]), "irr": fmt(r["irr"]), "temp": fmt(r["temp"])}
    try:
        for p, days in m.pcs_days(start, end).items():
            col = PCS_COLS.get(p)
            for d, v in days.items():
                if col and d.isoformat() in out:
                    out[d.isoformat()][col] = fmt(v)
    except Exception as e:
        print(f"  PCS 別は取得できず（{type(e).__name__}）")
    return out


def merge(rows, new):
    for k, r in new.items():
        old = rows.get(k, {})
        # 取れなかった項目（空欄）で、前に保存した値を消さない
        rows[k] = {c: (r.get(c) or old.get(c, "")) for c in FIELDS}
        rows[k]["date"] = k


def write_monthly(rows, path=MONTHLY_JSON):
    """月ごとの合計を power.html 用の JSON に書き出す。
    {"updated": ..., "months": {"YYYY-MM": {"kwh", "pcs1", "pcs2", "days", "mdays"}},
     "daily": {"YYYY-MM-DD": [kwh, 円, 平均日射量]}}
    days = データのある日数、mdays = その月の日数（途中の月の判定用）。
    daily は「日ごとの発電量」のグラフ用（日射量は日射計を付け直した IRR_FROM から）。"""
    months, daily = {}, {}
    num = lambda v: round(float(v), 1) if v not in (None, "") else None
    for k, r in rows.items():
        if not r.get("kwh"):
            continue
        mo = months.setdefault(k[:7], {"kwh": 0.0, "pcs1": 0.0, "pcs2": 0.0, "days": 0, "pcs_days": 0})
        mo["kwh"] += float(r["kwh"])
        mo["days"] += 1
        daily[k] = [num(r["kwh"]), num(r.get("yen")), num(r.get("irr")) if k >= IRR_FROM else None]
        if r.get("pcs1_kwh") and r.get("pcs2_kwh"):
            mo["pcs1"] += float(r["pcs1_kwh"])
            mo["pcs2"] += float(r["pcs2_kwh"])
            mo["pcs_days"] += 1
    for ym, mo in months.items():
        y, mth = map(int, ym.split("-"))
        mo["mdays"] = calendar.monthrange(y, mth)[1]
        for c in ("kwh", "pcs1", "pcs2"):
            mo[c] = round(mo[c], 1)
    data = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "months": dict(sorted(months.items())),
            "daily": dict(sorted(daily.items()))}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    print(f"グラフ用データ: {path}（{len(months)} か月）")


def write_perf(rows):
    try:
        import perf
        perf.write(rows)
    except Exception as e:
        print(f"性能比を作れず（{type(e).__name__}: {e}）")


def main():
    if "--chart" in sys.argv:            # グラフ用データだけ作り直す（みえるーぷには接続しない）
        write_monthly(load())
        write_perf(load())
        return
    m = Mieloop()
    rows = load()
    before = len(rows)
    today = date.today()
    if "--backfill" in sys.argv:
        empty = 0
        for y in range(BACKFILL_MAX_YEARS):
            end = today - timedelta(days=365 * y)
            start = end - timedelta(days=364)
            try:
                new = fetch(m, start, end)
            except Exception as e:
                print(f"{start}〜{end}: 取得できず（{type(e).__name__}）")
                new = {}
            got = sum(1 for r in new.values() if r.get("kwh"))
            print(f"{start}〜{end}: {got} 日")
            merge(rows, new)
            save(rows)                   # 1年ごとに保存（途中で止まっても取れた分は残る）
            empty = empty + 1 if got == 0 else 0
            if empty >= 2:
                break
    else:
        merge(rows, fetch(m, today - timedelta(days=RECENT_DAYS - 1), today))
        save(rows)
    have = sorted(k for k, r in rows.items() if r.get("kwh"))
    span = f"{have[0]}〜{have[-1]}" if have else "なし"
    print(f"保存: {ARCHIVE}（{len(rows)} 日・新規 {len(rows) - before} 日・期間 {span}）")
    try:
        write_monthly(rows)
    except Exception as e:               # グラフが作れなくても保存は済んでいる
        print(f"グラフ用データを作れず（{type(e).__name__}: {e}）")
    try:                                 # 性能比に使う過去の 1 時間ごとのデータを、毎晩少しずつ集める
        import power_hourly
        now = datetime.now()
        n = power_hourly.backfill(m, (today - date.fromisoformat(IRR_FROM)).days, now, limit=HOURLY_PER_NIGHT)
        if n:
            print(f"1 時間ごとの過去の分: {n} 日を追加")
    except Exception as e:
        print(f"1 時間ごとの過去の分を取れず（{type(e).__name__}: {e}）")
    write_perf(rows)


if __name__ == "__main__":
    main()
