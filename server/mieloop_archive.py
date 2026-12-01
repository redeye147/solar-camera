#!/usr/bin/env python3
"""みえるーぷの日別データを ConoHa に CSV で保存する（ConoHa の cron: 15 20 * * *）。

みえるーぷの古いデータは消えていくため、手元に残しておく。

  mieloop_archive.py              直近 RECENT_DAYS 日分を取り直して保存（毎日）
  mieloop_archive.py --backfill   みえるーぷに残っている過去の分を、1年ずつさかのぼって保存
                                  （2年続けてデータが無ければ止める。初回に1回）

保存先: ~/archive/mieloop_daily.csv（日付順・同じ日は新しい値で上書き）
  date, kwh（発電量）, yen（金額換算）, irr（平均日射量 W/m2）, temp（平均気温）,
  pcs1_kwh, pcs2_kwh（PCS ごとの発電量）
※ 日射量は 2026-05-04 に日射計を付け直す前は値が小さい（README の保守記録）。
"""
import csv, os, sys
from datetime import date, timedelta
from mieloop import Mieloop

ARCHIVE = os.path.expanduser("~/archive/mieloop_daily.csv")
FIELDS = ["date", "kwh", "yen", "irr", "temp", "pcs1_kwh", "pcs2_kwh"]
PCS_COLS = {"1": "pcs1_kwh", "2": "pcs2_kwh"}
RECENT_DAYS = 7          # 毎日取り直す日数（みえるーぷ側の後からの修正も反映する）
BACKFILL_MAX_YEARS = 20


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


def main():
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


if __name__ == "__main__":
    main()
