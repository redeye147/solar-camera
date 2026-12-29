#!/usr/bin/env python3
"""LINE 用の月報メール（ConoHa の cron: 毎月1日 20:05「5 20 1 * *」）。

前の月の 発電量・金額・過去3年の同じ月との比較・PCS ごとの発電量・天気（日射量）・
エラーの種類と回数・その月の考察 を、件名「[日報] 府馬_太陽光発電所 …月の月報」で送る
（日報と同じく、~/.solar_line.conf があれば ConoHa から LINE へ直接、無ければメール → GAS）。

  line_monthly_report.py                    前の月の月報を送る
  line_monthly_report.py --dry-run          送らずに表示する
  line_monthly_report.py --month 2026-11    その月の月報（--dry-run と一緒に使える）

データ:
  - 発電量・金額・PCS ごと: ~/archive/mieloop_daily.csv（mieloop_archive.py が保存）。
    送る前に、その月の分をみえるーぷから取り直して保存する（月末の値を確定させるため）
  - 天気: Open-Meteo の過去の気象データ（府馬付近の日射量の合計・雨の日数）。
    日射計（みえるーぷ）の値は 2026-05-04 より前が使えないため、過去の年と比べるのはこちら
  - エラー: 回線・自動更新の記録（network_alert）、撮影の欠け（画像の数）、
    撮影停止アラート（check_rpi.log）、みえるーぷの警報
考察は、上の数字から決まった規則で文章にする（AI ではない）。
"""
import calendar, csv, glob, json, os, re, statistics, sys, urllib.parse, urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
import camlist, line_api

SITE = "https://solar.redeye-lab.com"
ARCHIVE = os.path.expanduser("~/archive/mieloop_daily.csv")
IMAGE_DIR = "/var/www/html/solar/images"
ALERT_FILE = "/var/www/html/solar/network_alert.txt"
ALERT_ARCHIVE = os.path.expanduser("~/archive/network_alert.log")
RPI_LOG = os.path.expanduser("~/check_rpi.log")
CAPTURE_HOURS = range(4, 21)            # 定時撮影 4〜20時
PAST_YEARS = 3
WEATHER_LAT, WEATHER_LON = 35.79, 140.57
WEATHER_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"   # 2022年以降の過去の気象
RAIN_DAY_MM = 1.0
ROUTINE_ALERT_CODES = {"0064"}          # 毎晩の DC入力不足電圧（日没）は数えない
NEAR = 5                                # 考察で「ほぼ同じ」とみなす差（%）
ERR_SHOW = 3                            # エラーは多い順にこの種類まで表示（残りはまとめて件数だけ）

# 回線・自動更新の記録の分類（上から順に当てはめる。None は数えない＝復旧や正常のお知らせ）
ALERT_KINDS = [
    ("自動更新しました", None),
    ("自動更新", "自動更新の問題"),
    ("再起動します", "回線断で再起動"),
    ("インターネット断を検出", "回線断"),
    ("断が", "回線断（長引いた）"),
    ("SIM優先に切替", "LAN不通 → SIM に切替"),
    ("予備回線(SIM)で通信できません", "SIM 不通"),
    ("予備回線(SIM)が起動後も", "SIM 不通（長引いた）"),
    ("復旧処理失敗", "復旧処理の失敗"),
    ("復旧", None), ("戻しました", None),
]


def pct(a, b):
    return None if a is None or not b else (a / b - 1) * 100


def sp(p):
    """+5% / −12% の形。"""
    return "" if p is None else f"{'+' if p >= 0 else '−'}{abs(round(p))}%"


def month_range(y, m):
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


# ---------- 発電量 ----------

def refresh_archive(start, end):
    """その月の分をみえるーぷから取り直して保存する。失敗しても保存済みの値で続ける。"""
    try:
        import mieloop_archive as ma
        from mieloop import Mieloop
        rows = ma.load()
        ma.merge(rows, ma.fetch(Mieloop(), start, end))
        ma.save(rows)
        ma.write_monthly(rows)
        return None
    except Exception as e:
        return f"みえるーぷから取り直せず（{type(e).__name__}）。保存済みの値で作成"


def load_rows():
    with open(ARCHIVE, newline="", encoding="utf-8") as f:
        return {r["date"]: r for r in csv.DictReader(f)}


def f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def month_total(rows, y, m):
    """{kwh, yen, pcs1, pcs2, days, mdays}（データが無ければ None）。"""
    start, end = month_range(y, m)
    t = {"kwh": 0.0, "yen": 0.0, "pcs1": 0.0, "pcs2": 0.0, "days": 0, "pcs_days": 0,
         "mdays": end.day}
    d = start
    while d <= end:
        r = rows.get(d.isoformat())
        if r and f(r.get("kwh")) is not None:
            t["kwh"] += f(r["kwh"])
            t["yen"] += f(r.get("yen")) or 0
            t["days"] += 1
            if f(r.get("pcs1_kwh")) is not None and f(r.get("pcs2_kwh")) is not None:
                t["pcs1"] += f(r["pcs1_kwh"])
                t["pcs2"] += f(r["pcs2_kwh"])
                t["pcs_days"] += 1
        d += timedelta(days=1)
    return t if t["days"] else None


def full(t):
    return t is not None and t["days"] >= t["mdays"] - 3


def pcs_diff(t):
    """PCS2 が PCS1 より何 % 少ないか（−24 など）。"""
    if not t or not t["pcs_days"] or not t["pcs1"]:
        return None
    return pct(t["pcs2"], t["pcs1"])


# ---------- 天気 ----------

def fetch_weather(y, m):
    """その月の {rad: 日射量の合計 MJ/m², rain_days: 雨の日数}（取れなければ None）。"""
    start, end = month_range(y, m)
    q = urllib.parse.urlencode({
        "latitude": WEATHER_LAT, "longitude": WEATHER_LON, "timezone": "Asia/Tokyo",
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "daily": "shortwave_radiation_sum,precipitation_sum"})
    req = urllib.request.Request(f"{WEATHER_URL}?{q}", headers={"User-Agent": "solar-monthly-report"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)["daily"]
    rad = [v for v in d["shortwave_radiation_sum"] if v is not None]
    rain = [v for v in d["precipitation_sum"] if v is not None]
    if len(rad) < end.day - 3:
        return None
    return {"rad": sum(rad) * end.day / len(rad),           # 欠けた日は平均で補う
            "rain_days": sum(1 for v in rain if v >= RAIN_DAY_MM)}


# ---------- エラー ----------

def alert_lines(y, m):
    pre = f"{y}-{m:02d}-"
    seen = set()
    for path in (ALERT_FILE, ALERT_ARCHIVE):
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                seen.update(l.strip() for l in fh if l.startswith(pre))
    return sorted(seen)


def classify(line):
    for key, kind in ALERT_KINDS:
        if key in line:
            return kind
    return "その他の記録"


def capture_gaps(y, m, today, cam=None):
    """定時の撮影が届かなかった回数（そのカメラの画像が1枚も無い日は、画像の保存期間外
    またはカメラを付ける前として数えない）。"""
    cam = cam or camlist.load()[0]
    hours = CAPTURE_HOURS if cam["id"] == 1 else cam["hours"]
    start, end = month_range(y, m)
    miss, d = 0, start
    while d <= min(end, today - timedelta(days=1)):
        names = {n[9:13] for n in camlist.files(cam, d, IMAGE_DIR)}
        if names:
            miss += sum(1 for h in hours if f"{h:02d}00" not in names)
        d += timedelta(days=1)
    return miss


def rpi_stops(y, m):
    if not os.path.exists(RPI_LOG):
        return 0
    pre = f"{y}-{m:02d}-"
    with open(RPI_LOG, encoding="utf-8", errors="replace") as fh:
        return sum(1 for l in fh if l.startswith(pre) and "停止アラート送信" in l)


def mieloop_alerts(y, m):
    """みえるーぷの警報 {「PCS1 軽故障: …」: 回数}（取れなければ None）。"""
    try:
        from mieloop import Mieloop
        out = Counter()
        for a in Mieloop().alerts():
            o = a["occurred"]
            if o.year == y and o.month == m and a["code"] not in ROUTINE_ALERT_CODES:
                out[f"PCS{a['pcs']} {a['level']}: {a['message']}"] += 1
        return out
    except Exception:
        return None


def errors(y, m, today):
    """[(種類, 回数)] と、みえるーぷの警報を取れたか。"""
    kinds = Counter()
    for l in alert_lines(y, m):
        k = classify(l)
        if k:
            kinds[k] += 1
    cams = camlist.load()
    for c in cams:
        gaps = capture_gaps(y, m, today, c)
        if gaps:   # 1 台目は今までどおり「撮影の欠け」、2 台目からは名前を付ける
            kinds["撮影の欠け" if c["id"] == 1 else f"撮影の欠け（{c['name']}）"] += gaps
    stops = rpi_stops(y, m)
    if stops:
        kinds["撮影停止アラート"] += stops
    ml = mieloop_alerts(y, m)
    for k, n in (ml or {}).items():
        kinds[k] += n
    return kinds.most_common(), ml is not None


# ---------- 考察 ----------

def thoughts(cur, avg, w_cur, w_avg, pcs_now, pcs_past, errs):
    """数字から、その月の状況を短い文にする。"""
    out = []
    g = pct(cur["kwh"], avg)
    r = pct(w_cur["rad"], w_avg) if w_cur and w_avg else None
    if g is not None:
        if r is not None:
            eff = pct(cur["kwh"] / w_cur["rad"], avg / w_avg)      # 日射量あたりの発電量
            sky = ("日射量も例年並み" if abs(r) < NEAR else
                   f"日射量が例年より {abs(round(r))}% {'多く' if r > 0 else '少なく'}")
            out.append(f"発電量は過去{PAST_YEARS}年平均より {sp(g)}。{sky}、")
            if abs(eff) < NEAR:
                out[-1] += "発電量の増減は天気どおり（設備は例年並み）。"
            elif eff < 0:
                out[-1] += f"日射量のわりに発電量が {abs(round(eff))}% 少ない（天気以外の原因あり）。"
            else:
                out[-1] += f"日射量のわりに発電量が {round(eff)}% 多い。"
        else:
            out.append(f"発電量は過去{PAST_YEARS}年平均より {sp(g)}（天気のデータなし）。")
    if pcs_now is not None:
        if pcs_past is not None and pcs_now < pcs_past - NEAR:
            out.append(f"PCS2 は PCS1 より {abs(round(pcs_now))}% 少なく、例年（{abs(round(pcs_past))}%）より差が大きい。"
                       "PCS2 側の影・草・汚れが増えている可能性。")
        elif pcs_past is not None and pcs_now > pcs_past + NEAR:
            out.append(f"PCS2 と PCS1 の差は {abs(round(pcs_now))}% で、例年（{abs(round(pcs_past))}%）より小さい（改善）。")
        elif pcs_now < -NEAR:
            out.append(f"PCS2 は PCS1 より {abs(round(pcs_now))}% 少ない（例年と同程度。季節の影）。")
    net = sum(n for k, n in errs if k.startswith(("回線", "LAN", "SIM", "復旧")))
    stop = sum(n for k, n in errs if k in ("撮影停止アラート", "回線断で再起動"))
    pcs_alert = sum(n for k, n in errs if k.startswith("PCS"))
    if pcs_alert:
        out.append(f"みえるーぷの警報が {pcs_alert} 回出ている。内容の確認を。")
    if stop:
        out.append(f"撮影停止・再起動が {stop} 回あった。")
    elif net:
        out.append(f"回線の不調が {net} 回あったが、自動で復旧している。")
    elif not pcs_alert:
        gaps = sum(n for k, n in errs if k.startswith("撮影の欠け"))
        out.append(f"撮影の欠けが {gaps} 回あったが、ほかは問題なし。" if gaps
                   else "監視システムは1か月問題なし。")
    return out


# ---------- 本文 ----------

def build(y, m, today=None, info=None):
    today = today or date.today()
    info = {} if info is None else info
    start, end = month_range(y, m)
    note = refresh_archive(start, end)
    if note:
        info["refresh"] = note
    rows = load_rows()
    cur = month_total(rows, y, m)
    if not cur:
        return f"[日報] 府馬_太陽光発電所 {m}月の月報", f"{m}月の発電量のデータがありません"
    past = {y - k: month_total(rows, y - k, m) for k in range(1, PAST_YEARS + 1)}
    past_ok = {py: t for py, t in past.items() if full(t)}
    avg = statistics.mean(t["kwh"] for t in past_ok.values()) if past_ok else None

    lines = [f"⚡ {cur['kwh']:,.0f}kWh（{cur['yen']:,.0f}円）"
             + ("" if full(cur) else f"　※ {cur['days']}日分")]
    if past_ok:
        lines.append(f" 過去{len(past_ok)}年平均比 {sp(pct(cur['kwh'], avg))}")
        lines.append(" " + "・".join("{}年 {:,.0f}（{}）".format(py, t["kwh"], sp(pct(cur["kwh"], t["kwh"])))
                                     for py, t in sorted(past_ok.items(), reverse=True)))
    pcs_now = pcs_diff(cur)
    pcs_past_vals = [pcs_diff(t) for t in past_ok.values() if pcs_diff(t) is not None]
    pcs_past = statistics.mean(pcs_past_vals) if pcs_past_vals else None
    if pcs_now is not None:
        lines.append(f" PCS1 {cur['pcs1']:,.0f}・PCS2 {cur['pcs2']:,.0f}（PCS2 {sp(pcs_now)}"
                     + (f"・例年 {sp(pcs_past)}" if pcs_past is not None else "") + "）")

    w_cur, w_avg = None, None
    try:
        w_cur = fetch_weather(y, m)
        w_past = [w for w in (fetch_weather(py, m) for py in past_ok) if w]
        w_avg = statistics.mean(w["rad"] for w in w_past) if w_past else None
        if w_cur and w_avg:
            lines.append(f"☀ 日射量 例年比 {sp(pct(w_cur['rad'], w_avg))}・雨の日 {w_cur['rain_days']}日")
        elif w_cur:
            lines.append(f"☀ 雨の日 {w_cur['rain_days']}日")
    except Exception as e:
        info["weather"] = f"天気: 取得できず（{type(e).__name__}）"

    errs, ml_ok = errors(y, m, today)
    if errs:
        shown, rest = errs[:ERR_SHOW], errs[ERR_SHOW:]
        lines.append("🔧 " + "・".join(f"{k} {n}回" for k, n in shown)
                     + (f"・ほか {len(rest)}種 {sum(n for _, n in rest)}回" if rest else ""))
    else:
        lines.append("🔧 エラーなし" + ("" if ml_ok else "（みえるーぷの警報は確認できず）"))

    if avg:
        t = thoughts(cur, avg, w_cur, w_avg, pcs_now, pcs_past, errs)
        lines.append("💬 " + t[0])
        lines += [" " + x for x in t[1:]]
    lines.append(f"📊 グラフ {SITE}/power.html")
    try:                                    # 毎日 15 時の写真をつないだ GIF（timelapse.py が作る）
        import timelapse
        gif = timelapse.month_url(y, m, SITE)
        if gif:
            lines.append(f"🎞 {m}月の変化（GIF） {gif}")
    except Exception:
        pass
    return f"[日報] 府馬_太陽光発電所 {m}月の月報", "\n".join(lines)


def main():
    today = date.today()
    if "--month" in sys.argv:
        y, m = map(int, sys.argv[sys.argv.index("--month") + 1].split("-"))
    else:
        prev = today.replace(day=1) - timedelta(days=1)
        y, m = prev.year, prev.month
    info = {}
    subject, body = build(y, m, today, info)
    if "--dry-run" in sys.argv:
        print(subject); print(body)
        if info:
            print("\n--- 確認用（送信されません）---")
            for v in info.values():
                print(v)
        return
    print("送信成功" if line_api.notify(subject, body) else "送信失敗")


if __name__ == "__main__":
    main()
