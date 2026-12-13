#!/usr/bin/env python3
"""LINE 用の日報メール（ConoHa の cron: 5 20 * * *）。

~/.solar_line.conf があれば ConoHa から LINE へ直接送る（line_api.py）。無ければ
件名「[日報] 太陽光発電所 …」のメールを自分宛てに送り、Gmail の GAS が LINE に転送する。写真はプレビューせず、リンク（photo.html）だけを載せる
（GAS は「PHOTO: URL」の行を写真として送るため、その形にはしない）。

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
  - PCS1÷PCS2 の比（直近14日の晴れの日の中央値）が、去年の同時期（今日の前後15日・
    晴れの日）より 15% 以上悪い → 影・汚れ・一部停止の可能性。2台は同じ容量だが PCS2 側は
    冬に影がかかり、比は季節で 1.1（初夏）〜2.4（冬）と変わるため、同じ時期どうしで比べる。
    去年が無ければいちばん近い年、過去の年のデータが無ければ直近30日と比べる。
    比の値は毎日 PCS の行に表示し、過去3年の比は --dry-run で表示する
  - 晴れの日（平均日射量 100W/m2 以上）が EFF_STREAK 回続けて、発電効率（kWh÷日射量）が
    直近60日の晴れの日の中央値の 85% 未満（汚れ・影・故障の可能性）
  - みえるーぷの警報（軽故障・重故障、毎晩の「DC入力不足電圧」以外の通知）
  - 撮影の欠け、ネットワークの異常、撮影停止アラート
"""
import glob, json, os, re, statistics, sys, urllib.parse, urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
import camlist, line_api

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
PCS_DEV_WARN = 0.85                   # PCS1/PCS2 の比が平常の比のこれ未満（または逆数超え）で警告
PCS_PAST_YEARS = 3                    # 例年の比に使う年数
PCS_SEASON_DAYS = 15                  # 例年の同時期 = その年の今日の前後この日数
PCS_SEASON_MIN = 3                    # 例年の比に必要な晴れの日の数
PCS_SUNNY_SHARE = 0.6                 # 晴れの日 = 期間の上位1割の日の発電量のこの割合以上
PCS_RECENT_DAYS = 14                  # 今の比 = 直近この日数の晴れの日の中央値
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
    """天気の行（例: ☀ 晴れ 14℃/2℃・降水 0mm）。"""
    name, icon = wmo(w["code"])
    if not name:
        return None
    rain = w["rain"] or 0
    if rain >= 1 and w["code"] < 51:                  # 主にくもり・晴れでも雨や雪があった
        snow = any(c in (71, 73, 75, 77, 85, 86) for c in w["codes"])
        name += "（一時雪）" if snow else "（一時雨）"
    parts = []
    if w["tmax"] is not None and w["tmin"] is not None:
        parts.append(f"{w['tmax']:.0f}℃/{w['tmin']:.0f}℃")   # 最高/最低
    parts.append(f"降水 {rain:.0f}mm")
    return f"{icon} {name} " + "・".join(parts)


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


def shift_year(d, years):
    try:
        return d.replace(year=d.year + years)
    except ValueError:                      # 2/29
        return d.replace(year=d.year + years, day=28)


def pcs_rows(per, totals, irr):
    """PCS 別の値を {date: (PCS1, PCS2, 日射量)} にまとめる。合計と合わない日は除く
    （PCS 別に取れていない）。"""
    p1, p2 = PCS_IDS[:2]
    out = {}
    for d, v1 in per.get(p1, {}).items():
        v2, tot = per.get(p2, {}).get(d), totals.get(d)
        if v1 is None or v2 is None or not tot or abs(v1 + v2 - tot) > tot * 0.1:
            continue
        out[d] = (v1, v2, irr.get(d))
    return out


def sunny_ratios(rows, ref=None):
    """晴れの日（影の影響が出る日）の PCS1÷PCS2。曇りの日は影ができず 1 に近づくので除く。
    晴れの日は発電量で決める（日射量は過去と今で値の大きさが違い、比べられないため）:
    ref（省略時は rows）の上位1割の日の発電量の PCS_SUNNY_SHARE 以上を発電した日。"""
    totals = sorted(v1 + v2 for v1, v2, _ in (ref or rows).values())
    if not totals:
        return []
    top = totals[min(len(totals) - 1, int(len(totals) * 0.9))]
    need = max(PCS_MIN_KWH, top * PCS_SUNNY_SHARE)
    return [v1 / v2 for v1, v2, _ in rows.values() if v1 + v2 >= need and min(v1, v2) > 0]


def pcs_check(recent, past, today):
    """PCS の比を調べる。
    recent: 直近30日の {date: (PCS1, PCS2, 日射量)}、past: {何年前: 同じ形（その年の今日の前後 PCS_SEASON_DAYS 日）}
    返り値: (今日の {pcs: kWh} か None, 警告文か None, 表示用の比の文字列か None, 確認用の文字列)"""
    if len(PCS_IDS) != 2 or today not in recent:
        return None, None, None, "PCS の比: 今日の PCS 別データなし"
    p1, p2 = PCS_IDS
    v1, v2, _ = recent[today]
    vals = {p1: v1, p2: v2}
    if min(v1, v2) <= 0:
        if max(v1, v2) >= PCS_MIN_KWH / 2:
            return vals, f"⚠️ PCS{p1 if v1 <= 0 else p2} の発電量が 0（停止の可能性）", None, ""
        return vals, None, None, ""

    # 例年: 過去の年それぞれの同時期（晴れの日）の比。1:1 にいちばん近い年（いちばん良かった年）
    years = {}
    for y, rows in past.items():
        r = sunny_ratios(rows)
        if len(r) >= PCS_SEASON_MIN:
            years[y] = statistics.median(r)
    # 今の比: 直近 PCS_RECENT_DAYS 日の晴れの日の中央値（今日が曇りでも判定できる）
    cur = sunny_ratios({d: x for d, x in recent.items() if (today - d).days < PCS_RECENT_DAYS}, recent)
    now = statistics.median(cur) if cur else None
    yrs = "・".join(f"{today.year - y}年 {r:.2f}" for y, r in sorted(years.items()))
    info = (f"PCS{p1}÷PCS{p2}（晴れの日）: 直近{PCS_RECENT_DAYS}日 "
            f"{f'{now:.2f}（{len(cur)}日）' if now else 'なし'} / 例年の同時期: {yrs or 'データなし'}")

    if years:
        # 去年（無ければいちばん近い年）と比べる。いちばん良かった年と比べると、影の対策を
        # するまで冬は毎日警告になるため（長い悪化は確認用の各年の比で見る）
        near_y = min(years)
        base, label = years[near_y], f"{today.year - near_y}年の同時期"
    else:   # 過去の年のデータが無い: 直近30日（今日の前）の晴れの日と比べる（急な変化だけ）
        prev = sunny_ratios({d: x for d, x in recent.items() if d < today - timedelta(days=PCS_RECENT_DAYS - 1)}, recent)
        if len(prev) < EFF_MIN_SAMPLES:
            return vals, None, (f"比 {now:.2f}" if now else None), info
        base, label = statistics.median(prev), "直近30日"
    if not now:
        return vals, None, (f"{label} {base:.2f}" if years else None), info
    shown = (f"比 {now:.2f}・{'去年' if near_y == 1 else f'{today.year - near_y}年'} {base:.2f}"
             if years else f"比 {now:.2f}")
    rel = now / base
    if rel > 1 / PCS_DEV_WARN:
        return vals, (f"⚠️ PCS{p2} が{label}より約 {1 - 1 / rel:.0%} 少ない"
                      "（影・汚れ・一部停止?）"), shown, info
    if rel < PCS_DEV_WARN:
        return vals, (f"⚠️ PCS{p1} が{label}より約 {1 - rel:.0%} 少ない"
                      "（影・汚れ・一部停止?）"), shown, info
    return vals, None, shown, info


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
        return ["⚡ 発電量を取得できませんでした"], False

    by_date = {r["date"]: r for r in hist}
    t = by_date.get(today)
    month = [r for r in hist if r["date"].month == today.month and r["date"].year == today.year]
    mk = sum(r["kwh"] or 0 for r in month)
    my = sum(r["yen"] or 0 for r in month)
    lines = []
    # PCS ごとの発電量（直近30日分。平常の比と比べるため）
    pcs_today, pcs_warn, pcs_shown = None, None, None
    try:
        recent = pcs_rows(m.pcs_days(today - timedelta(days=30), today),
                          {r["date"]: r["kwh"] for r in hist}, {r["date"]: r["irr"] for r in hist})
        past = {}
        for y in range(1, PCS_PAST_YEARS + 1):
            c = shift_year(today, -y)
            a, b = c - timedelta(days=PCS_SEASON_DAYS), c + timedelta(days=PCS_SEASON_DAYS)
            try:
                tot = m.days(a, b)
                past[y] = pcs_rows(m.pcs_days(a, b), {r["date"]: r["kwh"] for r in tot},
                                   {r["date"]: r["irr"] for r in tot})
            except Exception:
                pass                         # その年のデータが無い
        pcs_today, pcs_warn, pcs_shown, pinfo = pcs_check(recent, past, today)
        if info is not None:
            info["pcs_hist"] = pinfo
    except Exception as e:
        if info is not None:
            info["pcs_hist"] = f"PCS の比: 取得できず（{type(e).__name__}）"
    if info is not None:
        info["pcs_compared"] = pcs_today is not None

    # 1行目: 今日の発電量・金額・日射量からの見込みに対する実績
    if t and t["kwh"] is not None:
        head = f"⚡ {t['kwh']:.1f}kWh（{yen(t['yen'])}）"
        exp = expected_kwh(hist, today, t["irr"])
        if exp and exp[0] > 0:
            head += f" 見込み {exp[0]:.0f}kWh の {t['kwh'] / exp[0]:.0%}"
            if info is not None:
                info["fit"] = (f"見込みの計算: 日射量 {t['irr']:.0f}W/m²・直近{EXP_DAYS}日のうち"
                               f" {exp[2]} 日・決定係数 R²={exp[1]:.2f}")
        lines.append(head)
        if pcs_today:
            lines.append(" " + "・".join(f"PCS{p} {v:.1f}" for p, v in pcs_today.items())
                         + (f"（{pcs_shown}）" if pcs_shown else ""))
    else:
        lines.append("⚡ 今日の発電量はまだありません")
    lines.append(f"📅 今月 {mk:,.0f}kWh（{yen(my)}）")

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
    cams = camlist.load()
    names = camlist.files(cams[0], today, IMAGE_DIR)                 # 1 台目
    for c in cams:
        shot = {n[9:11] for n in camlist.files(c, today, IMAGE_DIR)
                if n[11:13] == "00"}                                 # 定時（:00）の撮影
        hours = CAPTURE_HOURS if c["id"] == 1 else c["hours"]
        expected = [h for h in hours if h <= datetime.now().hour]
        got = sum(1 for h in expected if f"{h:02d}" in shot)
        if got < len(expected):
            who = "" if len(cams) == 1 else f"{c['name']}の"
            warnings.append(f"⚠️ {who}撮影 {got}/{len(expected)} 回（欠けあり）")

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
    # 正常なものだけ ✅ で並べる。異常なものは下の ⚠️ の行に出るので、ここには書かない
    ok = []
    if pcs_known and pcs_ok:
        ok.append("PCS ✅" if pcs_compared else "PCS ✅（比較なし）")
    if net_ok:
        ok.append("回線 ✅")
    return ([f"🔧 {'・'.join(ok)}"] if ok else []), sorted(names)


def pick_photo(names):
    """12 時の写真（無ければ 12 時にいちばん近い定時の写真、それも無ければ最後の写真）。"""
    if not names:
        return None
    timed = [n for n in names if n[11:13] == "00"] or names
    return min(timed, key=lambda n: (abs(int(n[9:11]) - 12), n))


def photo_lines(today, names):
    """📷 の行。カメラが 1 台なら今までどおり 1 行、2 台目からは名前付きで 1 台 1 行。"""
    cams = camlist.load()
    out = []
    for c in cams:
        files = names if c["id"] == 1 else camlist.files(c, today, IMAGE_DIR)
        pick = pick_photo(files)
        if not pick:
            continue
        # 画像そのものの URL だと LINE が写真を大きくプレビューするので、写真を開くだけの
        # ページ（photo.html）へのリンクにする。押すとその写真が開く
        when = f"{int(pick[9:11])}時" if pick[11:13] == "00" else f"{int(pick[9:11])}:{pick[11:13]}"
        label = f"{when}の写真" if len(cams) == 1 else f"{c['name']} {when}"
        out.append(f"📷 {label} {SITE}/photo.html?f={pick}")
    return out


def build(today, info=None):
    info = {} if info is None else info
    warnings = []
    lines, pcs_known = solar_section(today, warnings, info)
    try:
        wl = weather_line(fetch_weather(today) or {"code": None})
    except Exception as e:
        wl = None
        info["weather"] = f"天気: 取得できず（{type(e).__name__}）"
    if wl:   # 発電量の行のあと（今月の行の前）に置く
        at = next((i for i, l in enumerate(lines) if l.startswith("📅")), len(lines))
        lines.insert(at, wl)
    sys_lines, names = system_section(today, warnings, pcs_known, info.get("pcs_compared", False))
    body = "\n".join(lines + sys_lines)
    if warnings:
        body += "\n" + "\n".join(warnings)
    # 「PHOTO:」で始めると GAS が写真として送るので、ふつうのリンクの行にする
    for line in photo_lines(today, names):
        body += f"\n{line}"
    tag = "[日報][要確認]" if warnings else "[日報]"
    subject = f"{tag} 太陽光発電所"   # 日付は入れない（LINE 側で日付が重複するため）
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
    # ConoHa から LINE へ直接（~/.solar_line.conf があるとき）。無ければメールで送り GAS が転送する
    print("送信成功" if line_api.notify(subject, body) else "送信失敗")


if __name__ == "__main__":
    main()
