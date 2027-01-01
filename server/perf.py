#!/usr/bin/env python3
"""性能比と、影などによる損失（発電量グラフのページ用）。mieloop_archive.py が毎日 20:15 に呼ぶ。

1. 損失: PCS1 と PCS2 のパネルは同じ容量なので、PCS2 が PCS1 より少ない分を、PCS2 側の影・草・汚れ・
   不具合による損失とみなす（月ごとの PCS1 − PCS2。PCS2 の方が多い月は 0）。
   PCS1 側も影などで減っていれば、その分は入らない（少なめの見積もり）。
2. 性能比: 発電量 ÷ 日射量（発電所の日射計の 1 時間ごとの値の合計）。晴れ・曇りに左右されにくい。
   パネルの容量を入れてあれば本来の性能比（PR）、無ければ いちばん良い月を 100% とした割合。
   日射計を付け直した 2026-05-04 から。日射の少ない日（1kWh/m2 未満）は誤差が大きいので使わない。
   気温の補正はしていない（パネルは暑いほど効率が下がるので、夏は数 % 低く出る）。
3. 時間ごと: pcs_watch.py が残す 30 分ごとの PCS 別の値から、直近 30 日の PCS1・PCS2 の平均。影の時間帯がわかる。

  /var/www/html/solar/perf.json に書く

  perf.py               作る
  perf.py --print       作らずに表示する
  perf.py --kwp 50.4    パネルの容量（kW。PCS1 と 2 の合計）を保存して、作り直す
"""
import json, os, sys
from datetime import date, datetime, timedelta

OUT = "/var/www/html/solar/perf.json"
HOURLY = "/var/www/html/solar/hourly"
SAMPLES = os.path.expanduser("~/archive/pcs_samples")     # YYYYMMDD.json = [["HH:MM", {"1": kWh, "2": kWh}], ...]
PLANT = os.path.expanduser("~/.solar_plant.json")         # {"kwp": 容量}
MIN_SUN = 1.0              # 1 日の日射量（kWh/m2）がこれ未満の日は性能比に使わない
MIN_DAYS = 10              # この日数がそろった月を、性能比の比べる相手にする
PROFILE_DAYS = 30
HOURS = list(range(4, 21))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def losses(rows):
    """月ごとの損失 {"YYYY-MM": {"loss_kwh", "loss_yen", "pcs_days"}}。"""
    acc = {}
    for k, r in rows.items():
        p1, p2, kwh, yen = (_num(r.get(c)) for c in ("pcs1_kwh", "pcs2_kwh", "kwh", "yen"))
        if p1 is None or p2 is None:
            continue
        a = acc.setdefault(k[:7], [0.0, 0.0, 0.0, 0])
        a[0] += p1 - p2
        a[1] += kwh or 0
        a[2] += yen or 0
        a[3] += 1
    out = {}
    for ym, (d, kwh, yen, n) in acc.items():
        loss = max(0.0, d)
        out[ym] = {"loss_kwh": round(loss, 1), "loss_yen": round(loss * yen / kwh) if kwh else None, "pcs_days": n}
    return out


def yields(today, src=HOURLY):
    """月ごとの 発電量 ÷ 日射量（kWh ÷ kWh/m2）{"YYYY-MM": (値, 日数)}。終わった日だけ。"""
    from mieloop_archive import IRR_FROM
    acc = {}
    for n in sorted(os.listdir(src)) if os.path.isdir(src) else []:
        if len(n) != 13 or not n[:8].isdigit():
            continue
        day = f"{n[:4]}-{n[4:6]}-{n[6:8]}"
        if day < IRR_FROM or day >= today.isoformat():
            continue
        p = _load(os.path.join(src, n)) or {}
        sun = sum(v or 0 for v in p.get("irr_h", [])) / 1000
        if p.get("partial") is not None or sun < MIN_SUN or not p.get("kwh"):
            continue
        a = acc.setdefault(day[:7], [0.0, 0.0, 0])
        a[0] += p["kwh"]
        a[1] += sun
        a[2] += 1
    return {ym: (k / s, n) for ym, (k, s, n) in acc.items()}


def profile(today, src=SAMPLES):
    """直近の PCS 別の時間ごとの平均 {"days", "pcs1", "pcs2"}（kWh。HOURS の順）。"""
    tot = {"1": [0.0] * len(HOURS), "2": [0.0] * len(HOURS)}
    days = 0
    for i in range(1, PROFILE_DAYS + 1):
        s = _load(os.path.join(src, f"{today - timedelta(days=i):%Y%m%d}.json"))
        if not s:
            continue
        at = {t[:2]: v for t, v in reversed(s) if t[3:5] < "10"}     # その時の 00 分ごろの累計
        hs = sorted(at)
        if not hs or hs[0] > "07" or hs[-1] < "17":
            continue                                      # 日の出前から日の入り後までそろった日だけ
        cum = lambda h: {"1": 0.0, "2": 0.0} if f"{h:02d}" < hs[0] else at[hs[-1]] if f"{h:02d}" > hs[-1] \
            else at.get(f"{h:02d}", {})
        day = {p: [] for p in tot}
        for h in HOURS:
            for p in tot:
                x, y = cum(h).get(p), cum(h + 1).get(p)
                day[p].append(None if x is None or y is None else max(0.0, y - x))
        if any(v is None for p in tot for v in day[p]):
            continue                                      # 途中が欠けた日は使わない
        days += 1
        for p in tot:
            tot[p] = [a + b for a, b in zip(tot[p], day[p])]
    avg = lambda p: [round(v / days, 2) for v in tot[p]] if days else []
    return {"days": days, "hours": HOURS, "pcs1": avg("1"), "pcs2": avg("2")}


def build(rows, now=None, hourly=HOURLY, samples=SAMPLES, plant=PLANT):
    now = now or datetime.now()
    kwp = _num((_load(plant) or {}).get("kwp"))
    months = losses(rows)
    ys = yields(now.date(), hourly)
    best = max((v for v, n in ys.values() if n >= MIN_DAYS), default=None)
    base = kwp or best
    for ym, (v, n) in ys.items():
        months.setdefault(ym, {}).update({"pr": round(v / base * 100, 1) if base else None, "pr_days": n})
    return {"updated": f"{now:%Y-%m-%d %H:%M}", "kwp": kwp, "min_days": MIN_DAYS,
            "months": dict(sorted(months.items())), "profile": profile(now.date(), samples)}


def write(rows, out=OUT):
    d = build(rows)
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(out + ".tmp", out)
    return d


def show(d):
    print("性能比: " + (f"パネル {d['kwp']:g}kW で計算" if d["kwp"] else "いちばん良い月を 100% とした割合（容量が未設定）"))
    for ym, m in list(d["months"].items())[-13:]:
        pr = f"{m['pr']:.0f}%（{m['pr_days']}日）" if m.get("pr") is not None else "—"
        loss = f"{m['loss_kwh']:,.0f}kWh・{m['loss_yen'] or 0:,}円" if "loss_kwh" in m else "—"
        print(f"  {ym}  性能比 {pr}  PCS2 側の損失 {loss}")
    print(f"時間ごとの記録: {d['profile']['days']} 日分")


def main():
    import mieloop_archive
    if "--kwp" in sys.argv:
        kwp = float(sys.argv[sys.argv.index("--kwp") + 1])
        if not 1 <= kwp <= 2000:
            sys.exit("容量は kW で入れてください（例: 50.4）")
        with open(PLANT, "w") as f:
            json.dump({"kwp": kwp}, f)
    rows = mieloop_archive.load()
    show(build(rows) if "--print" in sys.argv else write(rows))


if __name__ == "__main__":
    main()
