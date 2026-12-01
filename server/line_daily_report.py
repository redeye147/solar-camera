#!/usr/bin/env python3
"""LINE 用の日報メール（ConoHa の cron: 5 20 * * *）。

件名「[日報] 太陽光発電所 …」のメールを自分宛てに送ると、Gmail の GAS が
本文を LINE に送り、本文の「PHOTO: URL」行を写真として送る。

  line_daily_report.py            日報を送る
  line_daily_report.py --dry-run  送らずに本文を表示する（確認用）

天気（1行目）:
  Open-Meteo（無料・登録不要）から、府馬付近（WEATHER_LAT/LON、地区の中心あたり）の
  天気・最高/最低気温・降水量を取る。気象モデルの値で、発電所の実測ではない。
  天気は 6〜18 時でいちばん多かった天気。降水が 1mm 以上あれば「一時雨」などを付ける。
  取れない日は天気の行を出さずに送る。

日射量からの見込み発電量:
  直近 EXP_DAYS 日の「平均日射量 → 発電量」を直線で近似し、今日の日射量なら
  どれだけ発電するはずかを出す（実績 ÷ 見込み も表示）。

知らせる異常（⚠️）:
  - PCS1 と PCS2 の発電量の比が、パネル容量の比（PCS_CAPACITY、同容量なら 1:1）から
    15% 以上ずれた（長く続いている不調も見逃さない）、または直近30日の平常の比から
    15% 以上ずれた（急な変化）→ 一部停止の可能性
  - 晴れの日（平均日射量 100W/m2 以上）が EFF_STREAK 回続けて、発電効率（kWh÷日射量）が
    直近60日の晴れの日の中央値の 85% 未満（汚れ・影・故障の可能性）
  - みえるーぷの警報（軽故障・重故障、毎晩の「DC入力不足電圧」以外の通知）
  - 撮影の欠け、ネットワークの異常、撮影停止アラート
"""
import glob, json, os, re, statistics, sys, urllib.parse, urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
import mailer

SITE = "https://solar.redeye-lab.com"
IMAGE_DIR = "/var/www/html/solar/images"
ALERT_FILE = "/var/www/html/solar/network_alert.txt"
ALERT_ARCHIVE = os.path.expanduser("~/archive/network_alert.log")
RPI_STATE = os.path.expanduser("~/check_rpi_state.json")
CAPTURE_HOURS = range(4, 21)          # 定時撮影 4〜20時
PCS_IDS = ["1", "2"]
SUNNY_IRR = 100                       # 晴れとみなす平均日射量 (W/m2)
EFF_WARN_RATIO = 0.85                 # 平常の発電効率に対してこれ未満で警告
EFF_MIN_SAMPLES = 5                   # 平常値の計算に必要な晴れの日の数
EFF_STREAK = 3                        # 晴れの日がこの回数続けて低いときだけ警告
EFF_BASE_DAYS = 30                    # 平常値に使う期間（日）。季節の変化に追従するため短め
PCS_WARN_RATIO = 0.5                  # 平常の比が無いとき: PCS 間の比がこれ未満で警告
PCS_DEV_WARN = 0.85                   # PCS1/PCS2 の比が平常の比のこれ未満（または逆数超え）で警告
PCS_CAPACITY = {"1": 1.0, "2": 1.0}  # PCS ごとのパネル容量の比（同じ容量なので 1:1）
PCS_MIN_KWH = 5                       # 合計発電量がこれ未満の日は PCS を比べない（誤差が大きい）
EXP_DAYS = 30                         # 見込み発電量の計算に使う日数
EXP_MIN_SAMPLES = 10
EXP_MIN_IRR = 10                      # これ未満の日射量の日は見込みの計算に使わない
ROUTINE_ALERT_CODES = {"0064"}        # 毎晩の DC入力不足電圧（日没）は知らせない
WEEKDAY = "月火水木金土日"
WEATHER_LAT, WEATHER_LON = 35.79, 140.57   # 香取市府馬あたり（地区の中心。発電所の位置ではない）
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_HOURS = range(6, 19)          # 天気を決める時間帯（6〜18時）
# WMO 天気コード → (表示, 絵文字)
WMO = [((0,), "快晴", "☀"), ((1,), "晴れ", "☀"), ((2,), "晴れ時々くもり", "⛅"),
       ((3,), "くもり", "☁"), ((45, 48), "霧", "🌫"), ((51, 53, 55, 56, 57), "霧雨", "🌦"),
       ((61, 63, 66, 80, 81), "雨", "🌧"), ((65, 67, 82), "大雨", "🌧"),
       ((71, 73, 75, 77, 85, 86), "雪", "❄"), ((95, 96, 99), "雷雨", "⛈")]


def yen(v):
    return f"{round(v):,}円" if v is not None else "-"


def wmo(code):
    for codes, name, icon in WMO:
        if code in codes:
            return name, icon
    return None, None


def fetch_weather(today):
    """Open-Meteo から今日の天気。{code, tmax, tmin, rain, codes} か None。"""
    q = urllib.parse.urlencode({
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON, "timezone": "Asia/Tokyo",
        "start_date": today.isoformat(), "end_date": today.isoformat(),
        "hourly": "weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum"})
    req = urllib.request.Request(f"{WEATHER_URL}?{q}", headers={"User-Agent": "solar-daily-report"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    hours = [(t, c) for t, c in zip(d["hourly"]["time"], d["hourly"]["weather_code"]) if c is not None]
    codes = [c for t, c in hours if int(t[11:13]) in WEATHER_HOURS]
    if not codes:
        return None
    count = Counter(codes)
    top = max(count, key=lambda c: (count[c], c))   # 同数なら悪いほう（コードが大きいほう）
    dy = d["daily"]
    return {"code": top, "codes": set(codes), "tmax": dy["temperature_2m_max"][0],
            "tmin": dy["temperature_2m_min"][0], "rain": dy["precipitation_sum"][0]}


def weather_line(w):
    """天気の行（例: ☀ 晴れ　最高 14℃・最低 2℃・降水 0mm）。"""
    name, icon = wmo(w["code"])
    if not name:
        return None
    rain = w["rain"] or 0
    if rain >= 1 and w["code"] < 51:                  # 主にくもり・晴れでも雨や雪があった
        snow = any(c in (71, 73, 75, 77, 85, 86) for c in w["codes"])
        name += "（一時雪）" if snow else "（一時雨）"
    parts = []
    if w["tmax"] is not None and w["tmin"] is not None:
        parts.append(f"最高 {w['tmax']:.0f}℃・最低 {w['tmin']:.0f}℃")
    parts.append(f"降水 {rain:.0f}mm")
    return f"{icon} {name}　" + "・".join(parts)


def efficiency_streak(hist, today):
    """直近の晴れの日 EFF_STREAK 回（今日を含む）がすべて平常の EFF_WARN_RATIO 未満なら
    その比率のリストを、そうでなければ None を返す。

    発電効率 = 発電量 ÷ 平均日射量。曇りの日は計算上高めに出るので晴れの日だけを使う。
    日が短くなる季節には少しずつ下がるため、平常値は直近 EFF_BASE_DAYS 日の
    晴れの日の中央値（判定対象の日は除く）とする。
    """
    sunny = [(r["date"], r["kwh"] / r["irr"]) for r in hist
             if r["date"] <= today and r["kwh"] and r["irr"] and r["irr"] >= SUNNY_IRR]
    if len(sunny) < EFF_STREAK or sunny[-1][0] != today:
        return None                                   # 今日が晴れでなければ判定しない
    recent = sunny[-EFF_STREAK:]
    start = recent[0][0]
    base = [e for d, e in sunny if start - timedelta(days=EFF_BASE_DAYS) <= d < start]
    if len(base) < EFF_MIN_SAMPLES:
        return None
    med = statistics.median(base)
    ratios = [e / med for _, e in recent]
    return ratios if all(r < EFF_WARN_RATIO for r in ratios) else None


def fit_line(pts):
    """最小二乗法で y = a*x + b。(a, b, 決定係数 R²) を返す。"""
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    sxy = sum((x - mx) * (y - my) for x, y in pts)
    syy = sum((y - my) ** 2 for _, y in pts)
    if not sxx:
        return None
    a = sxy / sxx
    r2 = (sxy * sxy / (sxx * syy)) if syy else 0.0
    return a, my - a * mx, r2


def expected_kwh(hist, today, irr):
    """直近 EXP_DAYS 日（今日を除く）から、日射量 irr のときの見込み発電量。
    (見込み kWh, R², 使った日数) か None を返す。"""
    pts = [(r["irr"], r["kwh"]) for r in hist
           if today - timedelta(days=EXP_DAYS) <= r["date"] < today
           and r["kwh"] is not None and r["irr"] is not None and r["irr"] >= EXP_MIN_IRR]
    if len(pts) < EXP_MIN_SAMPLES or irr is None:
        return None
    fit = fit_line(pts)
    if not fit:
        return None
    a, b, r2 = fit
    return max(a * irr + b, 0.0), r2, len(pts)


def pcs_check(per, totals, today):
    """PCS ごとの発電量 per = {pcs: {date: kWh}} から、今日の値と警告を返す。
    (今日の {pcs: kWh} か None, 警告文か None)。値が取れない・合計と合わない
    （PCS 別に取れていない）ときは (None, None)。"""
    if len(PCS_IDS) != 2:
        return None, None
    p1, p2 = PCS_IDS

    def pair(d):
        v1, v2, tot = per[p1].get(d), per[p2].get(d), totals.get(d)
        if v1 is None or v2 is None or not tot or abs(v1 + v2 - tot) > tot * 0.1:
            return None
        return v1, v2

    now = pair(today)
    if not now:
        return None, None
    vals = dict(zip(PCS_IDS, now))
    v1, v2 = now
    if v1 + v2 < PCS_MIN_KWH or min(now) <= 0:
        if max(now) >= PCS_MIN_KWH / 2 and min(now) <= 0:
            return vals, f"⚠️ PCS{p1 if v1 <= 0 else p2} の発電量が 0（停止の可能性）"
        return vals, None

    # 1) パネル容量どおりに発電しているか（不調が30日以上続いていても見逃さない）
    cap = (v1 / v2) / (PCS_CAPACITY.get(p1, 1.0) / PCS_CAPACITY.get(p2, 1.0))
    if cap < PCS_DEV_WARN:
        return vals, (f"⚠️ PCS{p1} の発電量が PCS{p2} より約 {1 - cap:.0%} 少ない"
                      f"（同じ容量のはず・一部停止の可能性）")
    if cap > 1 / PCS_DEV_WARN:
        return vals, (f"⚠️ PCS{p2} の発電量が PCS{p1} より約 {1 - 1 / cap:.0%} 少ない"
                      f"（同じ容量のはず・一部停止の可能性）")

    # 2) 急な変化（直近30日の平常の比と比べる）
    base = []
    for i in range(1, 31):
        pr = pair(today - timedelta(days=i))
        if pr and sum(pr) >= PCS_MIN_KWH and min(pr) > 0:
            base.append(pr[0] / pr[1])
    if len(base) >= EFF_MIN_SAMPLES:
        rel = (v1 / v2) / statistics.median(base)
        if rel < PCS_DEV_WARN:
            return vals, f"⚠️ PCS{p1} の発電量が平常より約 {1 - rel:.0%} 少ない（一部停止・汚れの可能性）"
        if rel > 1 / PCS_DEV_WARN:
            return vals, f"⚠️ PCS{p2} の発電量が平常より約 {1 - 1 / rel:.0%} 少ない（一部停止・汚れの可能性）"
    elif min(now) / max(now) < PCS_WARN_RATIO:
        return vals, f"⚠️ PCS の発電量に差（PCS{p1} {v1:.1f} / PCS{p2} {v2:.1f} kWh）一部停止の可能性"
    return vals, None


def pcs_ratio_summary(per):
    """確認用: 直近の PCS1÷PCS2 の比（発電 PCS_MIN_KWH 以上の日）の要約。"""
    p1, p2 = PCS_IDS[:2]
    rows = sorted((d, per[p1][d], per[p2][d]) for d in per[p1]
                  if per[p2].get(d) and per[p1][d] is not None and per[p1][d] + per[p2][d] >= PCS_MIN_KWH)
    if not rows:
        return "PCS の比: データなし"
    ratios = [a / b for _, a, b in rows]
    recent = "・".join(f"{d.month}/{d.day} {a:.1f}/{b:.1f}" for d, a, b in rows[-5:])
    return (f"PCS{p1}÷PCS{p2} の比: 中央値 {statistics.median(ratios):.2f}（最小 {min(ratios):.2f}・"
            f"最大 {max(ratios):.2f}・{len(rows)}日）\n  直近: {recent} kWh")


def solar_section(today, warnings, info=None):
    """発電量の行と、発電に関する警告を返す。取得できなければ説明の行を返す。"""
    step = "ログイン"
    try:
        from mieloop import Mieloop
        m = Mieloop()
        step = "CSV取得"
        hist = m.days(today - timedelta(days=60), today)
    except Exception as e:
        code = getattr(e, "code", "")
        warnings.append(f"⚠️ みえるーぷから発電量を取得できません（{step}: {type(e).__name__} {code}）".replace(" ）", "）"))
        return ["⚡ 発電量 取得できませんでした"], False

    by_date = {r["date"]: r for r in hist}
    t = by_date.get(today)
    month = [r for r in hist if r["date"].month == today.month and r["date"].year == today.year]
    mk = sum(r["kwh"] or 0 for r in month)
    my = sum(r["yen"] or 0 for r in month)
    lines = []
    # PCS ごとの発電量（直近30日分。平常の比と比べるため）
    pcs_today, pcs_warn = None, None
    try:
        per = m.pcs_days(today - timedelta(days=30), today)
        per = {p: per.get(p, {}) for p in PCS_IDS}
        pcs_today, pcs_warn = pcs_check(per, {r["date"]: r["kwh"] for r in hist}, today)
        if info is not None:
            info["pcs_hist"] = pcs_ratio_summary(per)
    except Exception:
        pass  # PCS 個別が取れなくても日報は送る
    if info is not None:
        info["pcs_compared"] = pcs_today is not None

    if t and t["kwh"] is not None:
        lines.append(f"⚡ 発電量 {t['kwh']:.1f} kWh（{yen(t['yen'])}）")
        if pcs_today:
            lines.append("   " + "・".join(f"PCS{p} {v:.1f}" for p, v in pcs_today.items()) + " kWh")
        if t["irr"] is not None:
            lines.append(f"   日射量 {t['irr']:.0f} W/m²")
        exp = expected_kwh(hist, today, t["irr"])
        if exp and exp[0] > 0:
            lines.append(f"   日射量からの見込み {exp[0]:.1f} kWh（実績 {t['kwh'] / exp[0]:.0%}）")
            if info is not None:
                info["fit"] = f"見込みの計算: 直近{EXP_DAYS}日のうち {exp[2]} 日・決定係数 R²={exp[1]:.2f}"
    else:
        lines.append("⚡ 発電量 今日のデータがまだありません")
    lines.append(f"📅 今月 {mk:,.0f} kWh（{yen(my)}）")

    # 発電効率の低下（晴れの日が EFF_STREAK 回続けて平常の 85% 未満のときだけ警告）
    ratios = efficiency_streak(hist, today)
    if ratios:
        txt = "・".join(f"{r:.0%}" for r in ratios)
        warnings.append(f"⚠️ 発電効率の低下が晴れの日 {EFF_STREAK} 回続いています"
                        f"（平常の {txt}）パネルの汚れ・影・故障の可能性")

    if pcs_warn:
        warnings.append(pcs_warn)

    # みえるーぷの警報（今日発生、日没の定常通知を除く）
    try:
        for a in m.alerts():
            if a["occurred"].date() == today and a["code"] not in ROUTINE_ALERT_CODES:
                warnings.append(f"⚠️ PCS{a['pcs']} {a['level']}: {a['message']}")
    except Exception:
        pass
    return lines, True


def is_info(line):
    """異常ではないお知らせの行（自動更新の成功）。"""
    return "自動更新しました" in line


def system_section(today, warnings, pcs_known=True, pcs_compared=True):
    """カメラ・回線の状態。"""
    names = [os.path.basename(f) for f in glob.glob(f"{IMAGE_DIR}/{today:%Y%m%d}_*.jpg")]
    shot = {n[9:11] for n in names if n[11:13] == "00"}            # 定時（:00）の撮影
    expected = [h for h in CAPTURE_HOURS if h <= datetime.now().hour]
    got = sum(1 for h in expected if f"{h:02d}" in shot)
    if got < len(expected):
        warnings.append(f"⚠️ 撮影 {got}/{len(expected)} 回（欠けあり）")

    seen = set()   # 20:05 のメールが送信後にアーカイブへ移すので、両方を見て重複を除く
    for path in (ALERT_FILE, ALERT_ARCHIVE):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                seen.update(l.strip() for l in f if l.startswith(f"{today:%Y-%m-%d}"))
    seen = {l for l in seen if not is_info(l)}           # 自動更新の成功はお知らせなので数えない
    upd = sum(1 for l in seen if "自動更新" in l)
    net = len(seen) - upd
    if net:
        warnings.append(f"⚠️ 回線の異常記録 {net} 件（20:05 のメール参照）")
    if upd:
        warnings.append(f"⚠️ 自動更新の問題 {upd} 件（20:05 のメール参照）")
    try:
        with open(RPI_STATE) as f:
            if json.load(f).get("alerted"):
                warnings.append("⚠️ 撮影停止アラート発信中")
    except (OSError, ValueError):
        pass

    pcs_ok = not any("PCS" in w for w in warnings)
    net_ok = not net
    pcs_txt = ("不明" if not pcs_known else "要確認 ⚠️" if not pcs_ok
               else "正常 ✅" if pcs_compared else "警報なし ✅（発電量の比較なし）")
    return [f"   PCS {len(PCS_IDS)}台 {pcs_txt}"
            f"　回線 {'異常なし ✅' if net_ok else '要確認 ⚠️'}"], sorted(names)


def photo_url(names):
    noon = [n for n in names if n[9:13] == "1200"]
    pick = noon[0] if noon else (names[-1] if names else None)
    return f"{SITE}/images/{pick}" if pick else None


def build(today, info=None):
    info = {} if info is None else info
    warnings = []
    lines, pcs_known = solar_section(today, warnings, info)
    try:
        wl = weather_line(fetch_weather(today) or {"code": None})
    except Exception as e:
        wl = None
        info["weather"] = f"天気: 取得できず（{type(e).__name__}）"
    if wl:
        lines.insert(0, wl)
    sys_lines, names = system_section(today, warnings, pcs_known, info.get("pcs_compared", False))
    body = "\n".join(lines) + "\n🔧 システム\n" + "\n".join(sys_lines)
    if warnings:
        body += "\n" + "\n".join(warnings)
    url = photo_url(names)
    if url:
        body += f"\nPHOTO: {url}"
    tag = "[日報][要確認]" if warnings else "[日報]"
    subject = f"{tag} 太陽光発電所 {today.month}/{today.day}({WEEKDAY[today.weekday()]})"
    return subject, body


def main():
    info = {}
    subject, body = build(date.today(), info)
    if "--dry-run" in sys.argv:
        print(subject); print(); print(body)
        print("\n--- 確認用（送信されません）---")
        print(info.get("fit", "見込みの計算: データ不足で出せません"))
        if "weather" in info:
            print(info["weather"])
        print("PCS ごとの比較: " + ("できた" if info.get("pcs_compared") else "できなかった（PCS別のデータなし）"))
        if "pcs_hist" in info:
            print(info["pcs_hist"])
        return
    print("送信成功" if mailer.send(subject, body) else "送信失敗")


if __name__ == "__main__":
    main()
