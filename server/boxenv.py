#!/usr/bin/env python3
"""箱の中の温度・湿度（Pi の box_env.py が ~/archive/box_env.csv に送ってくる値）。

  - check(now): 危ないときだけ LINE で知らせる（check_rpi.py が毎時呼ぶ）
      箱の温度 55℃ 以上 / 結露の心配が 1 時間続く / センサーが無いときは CPU 75℃ 以上
      結露の心配 = 湿度 90% 以上、または 箱の温度と露点の差が 3℃ 未満、
                   または 外の気温が箱の中の露点より低い（壁やふたの内側に結露しやすい。
                   箱が外気より 12℃ 以上暖かいときは、壁も暖かいとみなしてこの判定はしない）
      外の気温は Open-Meteo（日報の天気と同じ）から毎時取って ~/archive/outdoor_temp.json に貯める
      戻ったら [復旧] を 1 回送る（同じ通知は繰り返さない）
  - daily_line(now): 日報の 1 行（直近 24 時間の最高・最低、結露の心配があった時間）

1 行の形: 日時,CPU温度,箱の温度,箱の湿度,センサー名

使い方: python3 boxenv.py   直近 24 時間のまとめと、今の判定を表示（通知しない）
"""
import json, math, os, sys, urllib.parse, urllib.request
from datetime import datetime, timedelta

DATA = os.path.expanduser("~/archive/box_env.csv")
CHART = "/var/www/html/solar/box_env.json"   # 発電量ページのグラフ用（30分ごとの平均・30日分）
CHART_DAYS = 30
STATE = os.path.expanduser("~/boxenv_state.json")
OUTDOOR = os.path.expanduser("~/archive/outdoor_temp.json")   # {"YYYY-MM-DD HH:00": 外の気温}
OUTDOOR_DAYS = 40
WEATHER_LAT, WEATHER_LON = 35.79, 140.57    # 日報の天気と同じ（府馬あたり）
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"

BOX_HOT, BOX_HOT_OK = 55, 50        # 箱の温度（℃）: 知らせる / 戻ったとみなす
CPU_HOT, CPU_HOT_OK = 75, 68        # センサーが無いときの CPU 温度（℃）。80℃ で Pi が速度を落とす
HUM_WET, HUM_WET_OK = 90, 85        # 湿度（%）: 結露の心配 / 戻ったとみなす
DEW_SPREAD, DEW_SPREAD_OK = 3, 5    # 箱の温度 − 露点（℃）: これ未満で結露の心配 / これ以上で戻った
WALL_OK = 2                         # 外の気温が露点よりこれ以上高ければ、壁の結露の心配なし
WALL_COUPLED = 12                   # 箱が外気よりこれ以上暖かいときは、外気での判定をしない
                                    # （屋内に置いている・機器の熱で壁も暖かい。壁は外気ほど冷えない）
WET_MINUTES = 60                    # 結露の心配がこの時間ずっと続けば知らせる
FRESH_MINUTES = 30                  # これより古い値では判定しない（Pi の停止は別に知らせる）


def rows(since, path=None):
    """since 以降の値を [(日時, cpu, 温度, 湿度, センサー名)] で返す。"""
    out = []
    try:
        with open(path or DATA, encoding="utf-8") as f:
            for l in f:
                p = l.strip().split(",")
                if len(p) < 5:
                    continue
                try:
                    t = datetime.strptime(p[0], "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                if t < since:
                    continue
                num = lambda v: float(v) if v else None
                try:
                    out.append((t, num(p[1]), num(p[2]), num(p[3]), p[4]))
                except ValueError:
                    continue
    except OSError:
        pass
    out.sort(key=lambda r: r[0])
    return out


def dewpoint(t, rh):
    """露点（℃）。マグヌスの式（-45〜60℃ で誤差 0.4℃ 以内）。"""
    if t is None or rh is None or rh <= 0:
        return None
    g = math.log(rh / 100) + 17.62 * t / (243.12 + t)
    return 243.12 * g / (17.62 - g)


def load_outdoor(path=None):
    try:
        with open(path or OUTDOOR) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def update_outdoor(now=None, path=None):
    """Open-Meteo から直近 2 日分の 1 時間ごとの気温を取って、貯めてある分に足す。"""
    now = now or datetime.now()
    q = urllib.parse.urlencode({"latitude": WEATHER_LAT, "longitude": WEATHER_LON,
                                "timezone": "Asia/Tokyo", "hourly": "temperature_2m",
                                "past_days": 2, "forecast_days": 1})
    req = urllib.request.Request(f"{WEATHER_URL}?{q}", headers={"User-Agent": "solar-box-env"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    table = load_outdoor(path)
    limit = f"{now:%Y-%m-%d %H}:00"
    for t, v in zip(d["hourly"]["time"], d["hourly"]["temperature_2m"]):
        k = t.replace("T", " ")
        if v is not None and k <= limit:              # 予報（これからの時刻）は入れない
            table[k] = v
    old = f"{now - timedelta(days=OUTDOOR_DAYS):%Y-%m-%d %H}:00"
    table = {k: v for k, v in sorted(table.items()) if k >= old}
    tmp = (path or OUTDOOR) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(table, f, separators=(",", ":"))
    os.replace(tmp, path or OUTDOOR)
    return table


def outdoor_at(t, table):
    return table.get(f"{t:%Y-%m-%d %H}:00") if table else None


def dew_risk(temp, hum, out):
    """結露の心配があるか（湿度 90% 以上・露点との差 3℃ 未満・外気が露点より低い）。"""
    if temp is None or hum is None:
        return False
    td = dewpoint(temp, hum)
    return hum >= HUM_WET or temp - td < DEW_SPREAD or wall_cold(temp, td, out)


def wall_cold(temp, td, out, margin=0):
    """外気で冷えた壁が露点を下回りそうか。箱が外気よりずっと暖かいときは判定しない。"""
    return out is not None and temp - out < WALL_COUPLED and out < td + margin


def fmt_minutes(m):
    if m < 60:
        return f"{m}分"
    h = round(m / 30) / 2
    return f"{h:g}時間"


def daily_line(now=None, path=None, outdoor=None):
    """日報の 1 行。データが無ければ None。"""
    now = now or datetime.now()
    rs = rows(now - timedelta(hours=24), path)
    if not rs:
        return None
    ts = [r[2] for r in rs if r[2] is not None]
    hs = [r[3] for r in rs if r[3] is not None]
    if ts:
        line = f"🌡 箱 最高 {max(ts):.0f}℃・最低 {min(ts):.0f}℃"
        if hs:
            line += f"／湿度 最高 {max(hs):.0f}%"
            table = load_outdoor() if outdoor is None else outdoor
            risky = sum(1 for r in rs if dew_risk(r[2], r[3], outdoor_at(r[0], table))) * 5
            if risky >= 30:
                line += f"・結露注意 {fmt_minutes(risky)}"
        return line
    cs = [r[1] for r in rs if r[1] is not None]
    return f"🌡 Pi 最高 {max(cs):.0f}℃（CPU）" if cs else None


def judge(now, path=None, outdoor=None):
    """今の状態を {"hot": 文 or None, "wet": 文 or None} と、戻ったかの判定用の値で返す。"""
    rs = rows(now - timedelta(minutes=max(WET_MINUTES, FRESH_MINUTES) + 10), path)
    rs = [r for r in rs if r[0] <= now]
    if not rs or now - rs[-1][0] > timedelta(minutes=FRESH_MINUTES):
        return None                                   # 新しい値が無い（判定しない）
    t, cpu, temp, hum, name = rs[-1]
    st = {}
    if temp is not None:
        st["hot"] = (temp >= BOX_HOT, temp < BOX_HOT_OK, f"箱の中が {temp:.0f}℃", f"🟡 箱が高温 {temp:.0f}℃")
    elif cpu is not None:
        st["hot"] = (cpu >= CPU_HOT, cpu < CPU_HOT_OK, f"Pi の CPU が {cpu:.0f}℃（箱が高温の可能性）",
                     f"🟡 Pi が高温 {cpu:.0f}℃")
    if hum is not None and temp is not None:
        table = load_outdoor() if outdoor is None else outdoor
        win = [dew_risk(r[2], r[3], outdoor_at(r[0], table)) for r in rs
               if r[3] is not None and now - r[0] <= timedelta(minutes=WET_MINUTES)]
        wet = len(win) >= WET_MINUTES // 5 - 1 and all(win)
        td, out = dewpoint(temp, hum), outdoor_at(t, table)
        good = (hum < HUM_WET_OK and temp - td >= DEW_SPREAD_OK
                and not wall_cold(temp, td, out, WALL_OK))
        text = (f"箱の中で結露の心配（箱 {temp:.0f}℃・湿度 {hum:.0f}%・露点 {td:.0f}℃"
                + (f"・外 {out:.0f}℃" if out is not None else "") + "）")
        st["wet"] = (wet, good, text, "🟡 結露の心配")
    return st


def write_json(now=None, path=None, out=None, outdoor=None):
    """グラフ用に、30 分ごとの平均を CHART_DAYS 日分まとめて書く。
    1 点: [日時, 箱の温度, 湿度, CPU, 露点, 外の気温, 結露の心配（0/1）]"""
    now = now or datetime.now()
    table = load_outdoor() if outdoor is None else outdoor
    buckets = {}
    for t, cpu, temp, hum, name in rows(now - timedelta(days=CHART_DAYS), path):
        k = t.replace(minute=t.minute - t.minute % 30)
        o = outdoor_at(t, table)
        buckets.setdefault(k, []).append((temp, hum, cpu, dewpoint(temp, hum), o,
                                          1 if dew_risk(temp, hum, o) else 0))
    avg = lambda v: round(sum(v) / len(v), 1) if v else None
    pts = []
    for k, v in sorted(buckets.items()):
        p = [f"{k:%Y-%m-%d %H:%M}"] + [avg([x[i] for x in v if x[i] is not None]) for i in range(5)]
        p.append(1 if sum(x[5] for x in v) * 2 >= len(v) else 0)
        pts.append(p)
    tmp = (out or CHART) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated": f"{now:%Y-%m-%d %H:%M}", "points": pts,
                   "limits": {"hot": BOX_HOT, "wet": HUM_WET, "spread": DEW_SPREAD}}, f, separators=(",", ":"))
    os.replace(tmp, out or CHART)
    return len(pts)


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(s):
    with open(STATE, "w") as f:
        json.dump(s, f)


def notify(title, text, line=None):
    import errlog, line_api, mailer
    line_api.notify(title, text, fallback_mail=True, line=line)
    if line_api.configured():
        mailer.send(title, text)                     # 記録としてメールにも残す
    errlog.record("温度", text, ok=title.startswith("[復旧]"))


def check(now=None, path=None, send=notify, outdoor=None):
    now = now or datetime.now()
    if outdoor is None:
        try:
            outdoor = update_outdoor(now)
        except Exception:
            outdoor = load_outdoor()                  # 取れなければ貯めてある分で判定
    st = judge(now, path, outdoor)
    if st is None:
        return []
    state = load_state()
    sent = []
    for key, (bad, good, text, short) in st.items():
        if bad and not state.get(key):
            send(f"[要確認] {text}", text, line=short)
            state[key] = f"{now:%Y-%m-%d %H:%M}"
            sent.append(text)
        elif good and state.get(key):
            msg = ("箱の中の温度が戻りました" if key == "hot"
                   else "箱の中の結露の心配がなくなりました")
            send("[復旧] 箱の温度・湿度", f"{msg}（{text.split('（', 1)[-1]}",
                 line="✅ 箱の温度・湿度 戻りました")
            state.pop(key)
            sent.append("復旧 " + text)
    save_state(state)
    return sent


if __name__ == "__main__":
    now = datetime.now()
    if "--chart" in sys.argv:
        print(f"グラフ用データ: {CHART}（{write_json(now)} 点）")
        sys.exit()
    print(daily_line(now) or "データなし（Pi の box_env.py がまだ送っていない）")
    print("今の判定:", judge(now))
