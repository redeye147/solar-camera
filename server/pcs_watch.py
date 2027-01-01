#!/usr/bin/env python3
"""パワコン（PCS）の停止を見張り、すぐ LINE で知らせる（ConoHa の cron: 「*/30 6-18 * * *」）。

  1. みえるーぷの警報: 新しい警報（毎晩の「DC入力不足電圧」以外）が出たら知らせ、
     解除されたら「解除」を知らせる
  2. 発電量の止まり: 今日の PCS ごとの発電量（累計）を30分ごとに記録し、10〜15時（11〜2月は 11〜15時）に、
     片方は増えているのに、もう片方が WINDOW_MIN 分ほとんど増えていない状態が CONFIRM 回続いたら
     「停止の可能性」、また増え始めたら「再開」を知らせる（1日1回まで。曇りの日は両方とも少ないので知らせない）。
     冬の朝は PCS2 側に影がかかり、停止と同じ形に見えるため、時刻を遅らせ、続けて止まっていることを確かめる

通知は line_api.notify（LINE へ直接。設定が無ければメール）＋記録用のメール。

  pcs_watch.py            見張る（cron 用）
  pcs_watch.py --dry-run  通知せず、警報と今日の PCS ごとの発電量・判定を表示する（確認用）

あわせて、power_hourly.py で発電量グラフの「1 時間ごと」を書き直す（cron は 4〜20 時）
"""
import json, os, re, sys
from datetime import date, datetime, timedelta
import errlog, line_api, mailer

STATE = os.path.expanduser("~/pcs_watch_state.json")
ROUTINE_ALERT_CODES = {"0064"}       # 毎晩の DC入力不足電圧（日没）は知らせない
CHECK_HOURS = range(10, 15)          # 発電量の止まりを見る時間帯（10:00〜14:59）
WINTER_MONTHS = (11, 12, 1, 2)
WINTER_CHECK_HOURS = range(11, 15)   # 冬は朝の長い影を避けて 11:00 から
CONFIRM = 2                          # 30 分ごとの確認で、この回数続けて止まっていたら知らせる（約 2 時間）
WINDOW_MIN = 90                      # この時間の増え方で判定
STOP_KWH = 0.2                       # 増えた量がこれ未満なら「止まっている」
RUN_KWH = 2.0                        # もう片方がこれ以上増えていれば、日は照っている
ALERT_DAYS = 2                       # これより古い警報は知らせない（初回・取りこぼし対策）
SITE = "https://solar.redeye-lab.com"


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, ensure_ascii=False)
    os.replace(tmp, STATE)


def notify(title, text, dry, line=None):
    if dry:
        print(f"[通知しない（--dry-run）] {title}\n{text}\nLINE: {line}")
        return
    line_api.notify(title, text, fallback_mail=True, line=line)
    if line_api.configured():
        mailer.send(title, text)               # LINE とは別に、記録としてメールにも残す
    first = text.splitlines()[0].lstrip("⚠️✅ ") if text else ""
    errlog.record("PCS", re.sub(r"^\[.*?\]\s*", "", title) + (f"：{first}" if first else ""),
                  ok=title.startswith("[復旧]"))


def check_alerts(m, s, now, dry):
    """みえるーぷの警報の新規・解除を知らせる。"""
    first = "alerts" not in s                  # 初回は今ある警報を「知らせ済み」にするだけ
    known = s.setdefault("alerts", {})          # key → 解除済みか
    for a in m.alerts():
        if a["code"] in ROUTINE_ALERT_CODES:
            continue
        key = f"{a['occurred']:%Y-%m-%d %H:%M:%S}|{a['pcs']}|{a['code']}"
        resolved = bool(a["resolved"])
        if dry:
            print(f"警報: PCS{a['pcs']} {a['level']} {a['message']}（{a['occurred']:%m/%d %H:%M}"
                  f"{'・解除済み' if resolved else '・継続中'}）")
        old = known.get(key)
        recent = now - a["occurred"] < timedelta(days=ALERT_DAYS)
        if old is None:
            known[key] = resolved
            if not first and recent and not resolved:
                notify(f"[緊急] PCS{a['pcs']} {a['level']}",
                       f"⚠️ {a['message']}（{a['occurred']:%m/%d %H:%M} 発生）\n"
                       f"パワコンが止まっている可能性があります。みえるーぷで確認してください。\n{SITE}", dry,
                       line=f"🔴 PCS{a['pcs']} {a['level']} {a['occurred']:%m/%d %H:%M}\n{a['message']}")
        elif old is False and resolved:
            known[key] = True
            notify(f"[復旧] PCS{a['pcs']} 警報解除",
                   f"✅ {a['message']}（{a['occurred']:%m/%d %H:%M} 発生）は解除されました", dry,
                   line=f"✅ PCS{a['pcs']} 警報解除（{a['message']}）")
    # 古い記録は捨てる（ファイルが大きくならないように）
    cutoff = f"{now - timedelta(days=60):%Y-%m-%d}"
    for k in [k for k in known if k[:10] < cutoff]:
        del known[k]


def record_hourly(m, now, dry):
    """発電量グラフのページの「1 時間ごとの発電量」を、みえるーぷの 1 時間ごとの CSV から書き直す。"""
    try:
        import power_hourly
        page = power_hourly.update(m, now)
        if dry:
            print("1 時間ごと: " + "・".join(f"{h}時 {v:g}" for h, v in zip(page["hours"], page["kwh_h"]) if v)
                  + f"（合計 {page['kwh']:g}kWh・{page['yen']}円）")
    except Exception as e:
        print(f"{now:%Y-%m-%d %H:%M} 1 時間ごとの記録に失敗: {type(e).__name__}: {e}")


def check_output(m, s, now, dry):
    """片方の PCS だけ発電量が増えていなければ知らせる。"""
    today = now.date()
    per = m.pcs_days(today, today)
    vals = {p: d.get(today) for p, d in per.items()}
    if len(vals) < 2 or any(v is None for v in vals.values()):
        if dry:
            print(f"今日の PCS ごとの発電量: 取れず（{vals}）")
        return
    day = s.get("day")
    if not day or day.get("date") != today.isoformat():
        day = s["day"] = {"date": today.isoformat(), "samples": [], "stopped": {}, "suspect": {}}
    day["samples"].append([now.strftime("%H:%M"), vals])
    day["samples"] = day["samples"][-40:]
    if not dry:                                # 影の時間帯を調べるために残す（perf.py が使う）
        try:
            import perf
            os.makedirs(perf.SAMPLES, exist_ok=True)
            with open(os.path.join(perf.SAMPLES, f"{today:%Y%m%d}.json"), "w") as f:
                json.dump(day["samples"], f)
        except OSError as e:
            print(f"PCS 別の記録を保存できず: {e}")
    if dry:
        print("今日の PCS ごとの発電量（累計 kWh）: " + "・".join(f"PCS{p} {v:g}" for p, v in sorted(vals.items())))
    if now.hour not in (WINTER_CHECK_HOURS if now.month in WINTER_MONTHS else CHECK_HOURS):
        return
    # WINDOW_MIN 分前に近い記録と比べる
    base = None
    for t, v in day["samples"]:
        mins = (now - datetime.combine(today, datetime.strptime(t, "%H:%M").time())).total_seconds() / 60
        if mins >= WINDOW_MIN - 10:
            base = (t, v)
    if not base:
        return
    t0, v0 = base
    inc = {p: vals[p] - (v0.get(p) or 0) for p in vals}
    if dry:
        print(f"{t0} からの増え方: " + "・".join(f"PCS{p} {d:+.1f}" for p, d in sorted(inc.items())))
    stopped = day["stopped"]
    suspect = day.setdefault("suspect", {})
    for p, d in inc.items():
        others = [x for q, x in inc.items() if q != p]
        looks_stopped = d < STOP_KWH and max(others) >= RUN_KWH
        suspect[p] = suspect.get(p, 0) + 1 if looks_stopped else 0
        if dry and looks_stopped:
            print(f"PCS{p}: 止まっているように見える（{suspect[p]}/{CONFIRM} 回目）")
        if looks_stopped and suspect[p] >= CONFIRM and p not in stopped:
            stopped[p] = now.strftime("%H:%M")
            notify(f"[緊急] PCS{p} 停止の可能性",
                   f"⚠️ PCS{p} の発電量が {t0} から増えていません（{d:+.1f}kWh）。"
                   f"もう一方は {max(others):+.1f}kWh 発電しています。\n"
                   f"パワコンの停止・ブレーカー断の可能性。みえるーぷで確認してください。\n{SITE}", dry,
                   line=f"🔴 PCS{p} 停止の可能性 {now:%H:%M}")
        elif p in stopped and stopped[p] != "再開" and d >= RUN_KWH / 2:
            notify(f"[復旧] PCS{p} 発電再開", f"✅ PCS{p} の発電量が増え始めました（{stopped[p]} に停止を検出）", dry,
                   line=f"✅ PCS{p} 発電再開")
            stopped[p] = "再開"


def main():
    dry = "--dry-run" in sys.argv
    now = datetime.now()
    from mieloop import Mieloop
    s = load()
    try:
        m = Mieloop()
    except Exception as e:
        print(f"{now:%Y-%m-%d %H:%M} みえるーぷにログインできず: {type(e).__name__}")
        return
    record_hourly(m, now, dry)
    for f in (check_alerts, check_output):
        try:
            f(m, s, now, dry)
        except Exception as e:
            print(f"{now:%Y-%m-%d %H:%M} {f.__name__} 失敗: {type(e).__name__}: {e}")
    if not dry:
        save(s)


if __name__ == "__main__":
    main()
