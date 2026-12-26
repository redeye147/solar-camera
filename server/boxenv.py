#!/usr/bin/env python3
"""箱の中の温度・湿度（Pi の box_env.py が ~/archive/box_env.csv に送ってくる値）。

  - check(now): 危ないときだけ LINE で知らせる（check_rpi.py が毎時呼ぶ）
      箱の温度 55℃ 以上 / 湿度 90% 以上が 1 時間続く / センサーが無いときは CPU 75℃ 以上
      戻ったら [復旧] を 1 回送る（同じ通知は繰り返さない）
  - daily_line(now): 日報の 1 行（直近 24 時間の最高・最低）

1 行の形: 日時,CPU温度,箱の温度,箱の湿度,センサー名

使い方: python3 boxenv.py   直近 24 時間のまとめと、今の判定を表示（通知しない）
"""
import json, os, sys
from datetime import datetime, timedelta

DATA = os.path.expanduser("~/archive/box_env.csv")
CHART = "/var/www/html/solar/box_env.json"   # 発電量ページのグラフ用（30分ごとの平均・30日分）
CHART_DAYS = 30
STATE = os.path.expanduser("~/boxenv_state.json")

BOX_HOT, BOX_HOT_OK = 55, 50        # 箱の温度（℃）: 知らせる / 戻ったとみなす
CPU_HOT, CPU_HOT_OK = 75, 68        # センサーが無いときの CPU 温度（℃）。80℃ で Pi が速度を落とす
HUM_WET, HUM_WET_OK = 90, 85        # 湿度（%）: 結露の心配 / 戻ったとみなす
WET_MINUTES = 60                    # 湿度がこの時間ずっと高ければ知らせる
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


def daily_line(now=None, path=None):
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
        return line
    cs = [r[1] for r in rs if r[1] is not None]
    return f"🌡 Pi 最高 {max(cs):.0f}℃（CPU）" if cs else None


def judge(now, path=None):
    """今の状態を {"hot": 文 or None, "wet": 文 or None} と、戻ったかの判定用の値で返す。"""
    rs = rows(now - timedelta(minutes=max(WET_MINUTES, FRESH_MINUTES) + 10), path)
    rs = [r for r in rs if r[0] <= now]
    if not rs or now - rs[-1][0] > timedelta(minutes=FRESH_MINUTES):
        return None                                   # 新しい値が無い（判定しない）
    t, cpu, temp, hum, name = rs[-1]
    st = {}
    if temp is not None:
        st["hot"] = (temp >= BOX_HOT, temp < BOX_HOT_OK, f"箱の中が {temp:.0f}℃")
    elif cpu is not None:
        st["hot"] = (cpu >= CPU_HOT, cpu < CPU_HOT_OK, f"Pi の CPU が {cpu:.0f}℃（箱が高温の可能性）")
    win = [r[3] for r in rs if r[3] is not None and now - r[0] <= timedelta(minutes=WET_MINUTES)]
    if hum is not None:
        wet = len(win) >= WET_MINUTES // 5 - 1 and min(win) >= HUM_WET
        st["wet"] = (wet, hum < HUM_WET_OK, f"箱の中の湿度 {hum:.0f}%（結露の心配）")
    return st


def write_json(now=None, path=None, out=None):
    """グラフ用に、30 分ごとの平均を CHART_DAYS 日分まとめて書く。"""
    now = now or datetime.now()
    buckets = {}
    for t, cpu, temp, hum, name in rows(now - timedelta(days=CHART_DAYS), path):
        k = t.replace(minute=t.minute - t.minute % 30)
        buckets.setdefault(k, []).append((temp, hum, cpu))
    avg = lambda v: round(sum(v) / len(v), 1) if v else None
    pts = [[f"{k:%Y-%m-%d %H:%M}"] + [avg([x[i] for x in v if x[i] is not None]) for i in range(3)]
           for k, v in sorted(buckets.items())]
    tmp = (out or CHART) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated": f"{now:%Y-%m-%d %H:%M}", "points": pts,
                   "limits": {"hot": BOX_HOT, "wet": HUM_WET}}, f, separators=(",", ":"))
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


def notify(title, text):
    import errlog, line_api, mailer
    line_api.notify(title, text, fallback_mail=True)
    if line_api.configured():
        mailer.send(title, text)                     # 記録としてメールにも残す
    errlog.record("温度", text, ok=title.startswith("[復旧]"))


def check(now=None, path=None, send=notify):
    now = now or datetime.now()
    st = judge(now, path)
    if st is None:
        return []
    state = load_state()
    sent = []
    for key, (bad, good, text) in st.items():
        if bad and not state.get(key):
            send(f"[要確認] {text}", text + "\n詳しくはメニュー「エラー」")
            state[key] = f"{now:%Y-%m-%d %H:%M}"
            sent.append(text)
        elif good and state.get(key):
            what = "温度" if key == "hot" else "湿度"
            send("[復旧] 箱の温度・湿度", f"箱の中の{what}が戻りました（{text}）")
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
