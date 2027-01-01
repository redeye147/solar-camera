#!/usr/bin/env python3
"""LINE のメニュー「今すぐ通知」: 押した人にだけ、その時点の状態を返事する（ConoHa で使う）。

流れ: メニューのボタン（postback）→ LINE の Webhook → https://solar.redeye-lab.com/capture/line
      → capture_trigger.py が署名を確かめてこのスクリプトを起動 → 返事（応答メッセージ）。
応答メッセージは月 200 通の無料枠に数えない。返事に使う合言葉（replyToken）は約 1 分で切れるので、
みえるーぷや天気が遅いときは待ちすぎず、保存してある値で返す。
IP・回線の名前は載せない（status_page.py・errlog.py の文を使う）。

  line_now.py --print   送らずに、返事の内容を表示する
  line_now.py --reply   標準入力の JSON（{"tokens": [replyToken, …]}）に返事する（capture_trigger.py が使う）
"""
import json, os, sys, threading, urllib.parse, urllib.request
from datetime import datetime, timedelta

TITLE = "府馬_太陽光発電所"
KEYCAP = {"1": "1️⃣", "2": "2️⃣"}
POWER_WAIT, WEATHER_WAIT = 25, 8     # 秒。これより遅ければ保存してある値を使う・天気は省く
MAX_ERRORS = 3


def _run(func, wait):
    """func を最大 wait 秒待つ。間に合わない・失敗したときは None。"""
    box = {}

    def work():
        try:
            box["v"] = func()
        except Exception as e:
            print(f"{datetime.now():%Y-%m-%d %H:%M} {func.__name__} 失敗: {type(e).__name__}: {e}", file=sys.stderr)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, box, wait


def _saved_power(day):
    import power_hourly
    try:
        with open(os.path.join(power_hourly.OUT, f"{day:%Y%m%d}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _saved_pcs(now):
    """pcs_watch.py の今日の最後の記録 {"1": kWh, "2": kWh}（30 分ごと）。"""
    import pcs_watch
    day = pcs_watch.load().get("day") or {}
    samples = day.get("samples") if day.get("date") == now.date().isoformat() else None
    return samples[-1][1] if samples else None


def power_line(now, page, pcs=None, live=True):
    """例: ⚡ 5.0kWh（160円）(PCS1️⃣:3.6,2️⃣:1.4)。時刻は見出しにあるので、保存してある古い値のときだけ付ける。"""
    if not page:
        return "⚡ 発電量を取得できません" if now.hour >= 4 else "⚡ まだ発電していません（夜間）"
    line = f"⚡ {page['kwh']:.1f}kWh（{page['yen']:,}円）"
    vals = [f"{KEYCAP.get(k, k)}:{v:.1f}" for k, v in sorted((pcs or {}).items()) if v is not None]
    if vals:
        line += f"(PCS{','.join(vals)})"
    return line if live or now.hour > 20 else f"{line} {page['updated'][11:16]} 時点"


def fetch_weather(now):
    """今の天気・気温と、今日ここまでの降水量。"""
    from line_daily_report import WEATHER_LAT, WEATHER_LON, WEATHER_URL
    q = urllib.parse.urlencode({"latitude": WEATHER_LAT, "longitude": WEATHER_LON, "timezone": "Asia/Tokyo",
                                "current": "temperature_2m,weather_code,is_day", "hourly": "precipitation",
                                "start_date": f"{now:%Y-%m-%d}", "end_date": f"{now:%Y-%m-%d}"})
    req = urllib.request.Request(f"{WEATHER_URL}?{q}", headers={"User-Agent": "solar-daily-report"})
    with urllib.request.urlopen(req, timeout=WEATHER_WAIT) as r:
        return json.load(r)


def weather_line(d, now):
    from line_daily_report import wmo
    cur = d["current"]
    _, icon = wmo(cur["weather_code"])
    if cur["weather_code"] in (0, 1) and not cur.get("is_day", 1):
        icon = "🌙"
    # 1 時間ごとの降水量は「その時刻までの 1 時間」の量なので、今の時刻までを足す
    rain = sum(v or 0 for t, v in zip(d["hourly"]["time"], d["hourly"]["precipitation"])
               if int(t[11:13]) <= now.hour)
    return f"{icon or '🌡'} {cur['temperature_2m']:.0f}℃・今日の降水 {rain:.0f}mm"


def box_line(now):
    import boxenv
    rs = [r for r in boxenv.rows(now - timedelta(minutes=boxenv.FRESH_MINUTES)) if r[0] <= now]
    if not rs or rs[-1][2] is None:
        return "🌡 箱 新しい値がありません"
    return f"🌡 箱 {rs[-1][2]:.0f}℃" + (f"・湿度 {rs[-1][3]:.0f}%" if rs[-1][3] is not None else "")


def error_lines(status):
    """「今の状態」ページの ❌・⚠️ を、重いものから最大 3 件。"""
    bad = [i for lv in ("ng", "warn") for i in status["items"] if i["level"] == lv]
    if not bad:
        return ["🔧 異常なし"]
    out = []
    for i in bad[:MAX_ERRORS]:
        text = i["text"].split("\n")[-1]              # 2 行目があれば、そこに異常の中身がある
        if i["name"] == "箱" and "結露の心配" in text and "なし" not in text:
            text = "結露の心配"
        out.append(f"{'❌' if i['level'] == 'ng' else '⚠️'} {i['name']}：{text}")
    if len(bad) > MAX_ERRORS:
        out.append(f"ほか {len(bad) - MAX_ERRORS} 件（メニュー「今の状態」）")
    return out


def photo(now):
    import check_rpi
    from line_daily_report import SITE
    name, t = check_rpi.latest_image()
    if not name:
        return []
    day = "" if t.date() == now.date() else f"{t.month}/{t.day} "
    return [{"label": f"{day}{t:%H:%M} の写真", "url": f"{SITE}/photo.html?f={name}"}]


def build(now=None):
    """(見出し, 本文, 写真のリンク)"""
    now = now or datetime.now()

    got = {}                                           # 途中で時間切れでも、取れた分は使う

    def live_power():
        import power_hourly
        from mieloop import Mieloop
        m = Mieloop()
        got["page"] = power_hourly.update(m, now)
        today = now.date()
        got["pcs"] = {k: d.get(today) for k, d in m.pcs_days(today, today).items()}

    def weather():
        return weather_line(fetch_weather(now), now)
    jobs = {"w": _run(weather, WEATHER_WAIT)}
    if 4 <= now.hour <= 20:                            # 夜は発電しないので取りに行かない
        jobs["p"] = _run(live_power, POWER_WAIT)
    res = {}
    for k, (t, box, wait) in jobs.items():
        t.join(wait)
        res[k] = box.get("v")

    def safe(func, *a, default=None):
        try:
            return func(*a)
        except Exception as e:
            print(f"{now:%Y-%m-%d %H:%M} {func.__name__} 失敗: {type(e).__name__}: {e}", file=sys.stderr)
            return default

    def errors():
        import status_page
        return error_lines(status_page.build(now))
    page = got.get("page")
    lines = [power_line(now, page or _saved_power(now.date()),
                        got.get("pcs") or safe(_saved_pcs, now), live=bool(page)),
             res["w"] or "天気を取得できません",
             safe(box_line, now, default="🌡 箱 取得できません")]
    lines += safe(errors, default=["🔧 機器の状態を取得できません"])
    return f"{TITLE} {now.month}/{now.day} {now:%H:%M}", "\n".join(lines), safe(photo, now, default=[])


def main():
    if "--reply" in sys.argv:
        tokens = json.load(sys.stdin).get("tokens") or []
        import line_api
        from line_daily_report import line_message
        subject, body, photos = build()
        msg = line_message(subject, body, {"photos": photos})
        msg["contents"]["size"] = "giga"               # 発電量の行が折り返さないように幅を広くする
        ok = all([line_api.reply(t, [msg]) for t in tokens])
        print(f"{datetime.now():%Y-%m-%d %H:%M} 今すぐ通知: {len(tokens)} 件 {'送信成功' if ok else '送信失敗'}")
    else:
        subject, body, photos = build()
        print(subject)
        print(body)
        for p in photos:
            print(f"📷 {p['label']}を見る → {p['url']}")
    sys.stdout.flush()
    os._exit(0)                                        # 間に合わなかった取得を待たずに終わる


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
