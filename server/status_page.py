#!/usr/bin/env python3
"""「今の状態」ページ（status.html）のデータを作る。ConoHa で 5 分ごと（cron）。

集めるもの（どれも ConoHa にすでにあるもの）:
  - Pi の状態: ~/archive/pi_status.json（Pi の box_env.py が 5 分ごとに送る）
  - カメラ: 最新の写真と、撮影停止アラート（check_rpi.py の状態）
  - PCS: pcs_watch.py の今日の記録（30 分ごと）と、警報・停止の状態
  - 箱: ~/archive/box_env.csv の最新の値と、結露・高温の状態（boxenv.py）
  - 異常: errors.json の今日の件数

/var/www/html/solar/status.json に書く。公開ページなので IP・回線の名前は入れない。

あわせて Pi の起動時刻の変化を ~/archive/pi_boots.jsonl に残す。毎晩の電源断（2:50〜3:20 の起動）
以外の起動は「予定外の再起動」。回線の見張りの再起動でもなければ、エラー履歴（種類「再起動」）に残し、
日報に ⚠️ を出す（ウォッチドッグの再起動・停電・手動など）。

Pi の健康記録（電波・SD カードの空き・メモリ・負荷）を 10 分ごとに ~/archive/pi_health.csv に残し、
直近 7 日分の電波を health.json に書く（status.html のグラフ用）。回線断などを後から調べるため。

使い方: python3 status_page.py          作る
        python3 status_page.py --print  作らずに表示する
        python3 status_page.py --ack    直近 24 時間の予定外の再起動を「確認済み（自分でした）」にする
        python3 status_page.py --ack "2027-01-02 14:53"   その時刻の起動だけ（エラーのページのボタンが使う）
"""
import csv, json, os, sys
from datetime import datetime, timedelta

HOME = os.path.expanduser("~")
OUT = "/var/www/html/solar/status.json"
PI_STATUS = os.path.join(HOME, "archive/pi_status.json")
PI_STALE_MIN = 15          # Pi からの連絡がこれより古ければ ❌
BOOTS = os.path.join(HOME, "archive/pi_boots.jsonl")
NET_ALERTS = ("/var/www/html/solar/network_alert.txt", os.path.join(HOME, "archive/network_alert.log"))
HEALTH = os.path.join(HOME, "archive/pi_health.csv")
HEALTH_JSON = "/var/www/html/solar/health.json"
HEALTH_COLS = ["time", "signal", "tech", "sd_free_mb", "sd_fs_errors", "sd_io_errors", "mem_pct", "load15"]
HEALTH_EVERY_MIN = 10      # この間隔で残す
HEALTH_KEEP_DAYS = 180
SD_FREE_WARN = 15          # SD カードの空き（%）がこれ未満なら ⚠️
MEM_WARN = 10              # メモリの空き（%）がこれ未満のまま 3 回（約 30 分）続いたら ⚠️
LOAD_WARN = 4.0            # 15 分の平均の負荷（Pi Zero は 1 で手いっぱい）。撮影や送信では超えない値
OK, WARN, NG, NA = "ok", "warn", "ng", "na"


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _t(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def ago(t, now):
    m = int((now - t).total_seconds() // 60)
    if m < 1:
        return "たった今"
    if m < 60:
        return f"{m}分前"
    if m < 60 * 24:
        return f"{m // 60}時間前"
    return f"{m // (60 * 24)}日前"


def hm(t, now):
    return f"{t:%H:%M}" if t.date() == now.date() else f"{t.month}/{t.day} {t:%H:%M}"


def pi_items(now, path=PI_STATUS):
    st = _load(path, {}) or {}
    t = _t(st.get("time"))
    if not t:
        return [("Pi", NG, "連絡の記録がありません")], None
    alive = now - t <= timedelta(minutes=PI_STALE_MIN)
    boot = _t(st.get("boot"))
    items = [("Pi", OK if alive else NG,
              f"最後の連絡 {hm(t, now)}（{ago(t, now)}）" + (f"・起動 {hm(boot, now)}" if boot else "")
              + ("" if alive else "\n連絡がありません（回線断・停止の可能性）"))]
    ub = unplanned_boots(now - timedelta(hours=24))
    if alive and ub:
        items[0] = ("Pi", WARN, items[0][2] + f"\n予定外の再起動 {len(ub)} 回（{'・'.join(f'{x:%H:%M}' for x in ub[-3:])}）")
    link = st.get("link", "")
    detail = link + "".join(f"・{x}" for x in [st.get("tech"), f"電波 {st['signal']}%" if "signal" in st else None] if x)
    if not alive:
        items.append(("回線", NA, f"{detail}（{hm(t, now)} の時点）"))
    elif link == "なし":
        items.append(("回線", NG, "外につながっていません"))
    elif "PPP" in link or (st.get("signal") is not None and st["signal"] < 20):
        items.append(("回線", WARN, detail))
    else:
        items.append(("回線", OK, detail))
    if "traffic_mb" in st:
        lim = st.get("traffic_limit") or 0
        pct = st["traffic_mb"] / lim * 100 if lim else 0
        items.append(("SIM通信量", WARN if pct > 80 else OK,
                      f"{st['traffic_from']}から {st['traffic_mb']:,}MB / {lim:,}MB（{pct:.0f}%）"))
    if st.get("retry"):
        items.append(("再送待ち", WARN, f"送れていない写真 {st['retry']} 枚（つながれば自動で送る）"))
    return items + health_items(st, alive), alive


def health_items(st, alive, path=None):
    """SD カードとメモリ・負荷。古い Pi のプログラムからは届かないので、そのときは出さない。"""
    out = []
    if st.get("sd_total_mb"):
        pct = st["sd_free_mb"] / st["sd_total_mb"] * 100
        err = (st.get("sd_fs_errors") or 0) + (st.get("sd_io_errors") or 0)
        known = "sd_fs_errors" in st or "sd_io_errors" in st
        txt = f"空き {st['sd_free_mb'] / 1024:.1f}GB（{pct:.0f}%）" + (
            f"\n読み書きエラー {err} 件（カードの交換を考える）" if err else "・エラーなし" if known else "")
        out.append(("SDカード", WARN if err or pct < SD_FREE_WARN else OK, txt))
    if "mem_pct" in st:
        last = [r.get("mem_pct") for r in health_rows(path)[-3:]]
        low = len(last) == 3 and all(v not in (None, "") and float(v) < MEM_WARN for v in last)
        busy = (st.get("load15") or 0) > LOAD_WARN
        txt = f"メモリの空き {st['mem_pct']}%" + (f"・負荷 {st['load15']:.1f}" if "load15" in st else "")
        out.append(("Piの余裕", WARN if low or busy else OK, txt + ("\n重くなっています" if low or busy else "")))
    return out if alive else [(n, NA, t) for n, _, t in out]


def health_rows(path=None):
    try:
        with open(path or HEALTH, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def track_health(now, src=PI_STATUS, path=HEALTH, out=HEALTH_JSON):
    """Pi の健康記録を 1 行足し、グラフ用の JSON を書く。同じ知らせは二度書かない。"""
    st = _load(src, {}) or {}
    t = _t(st.get("time"))
    rows = health_rows(path)
    last = _t(rows[-1]["time"]) if rows else None
    if not t or (last and t - last < timedelta(minutes=HEALTH_EVERY_MIN)):
        return
    rows.append({c: st.get(c, "") for c in HEALTH_COLS})
    limit = f"{now - timedelta(days=HEALTH_KEEP_DAYS):%Y-%m-%d %H:%M}"
    if len(rows) == 1 or rows[0]["time"] < limit:          # 初回と、古い行を捨てるときだけ全部書き直す
        rows = [r for r in rows if r["time"] >= limit]
        with open(path + ".tmp", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, HEALTH_COLS)
            w.writeheader()
            w.writerows(rows)
        os.replace(path + ".tmp", path)
    else:
        with open(path, "a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, HEALTH_COLS).writerow(rows[-1])
    since = f"{now - timedelta(days=7):%Y-%m-%d %H:%M}"
    hours = {}                                             # 1 時間ごとの、いちばん弱いときの電波
    for r in rows:
        if r["time"] >= since and r["signal"] not in (None, ""):
            k = r["time"][:13]
            hours[k] = min(hours.get(k, 999), int(r["signal"]))
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"updated": f"{now:%Y-%m-%d %H:%M}", "signal": [[k + ":00", v] for k, v in sorted(hours.items())]}, f)
    os.replace(out + ".tmp", out)


def camera_items(now):
    import check_rpi
    name, t = check_rpi.latest_image()
    state = _load(check_rpi.STATE, {}) or {}
    if not name:
        return [("カメラ", NG, "写真がありません")]
    txt = f"最後の写真 {hm(t, now)}（{ago(t, now)}）"
    if state.get("alerted"):
        return [("カメラ", NG, txt + "\n撮影停止のお知らせ中")]
    cams = state.get("cams", {})
    bad = [k for k, v in cams.items() if v.get("alerted")]
    if bad:
        return [("カメラ", WARN, txt + f"\nカメラ{'・'.join(bad)} が撮影停止")]
    return [("カメラ", OK, txt)]


def pcs_items(now):
    import pcs_watch
    s = _load(pcs_watch.STATE, {}) or {}
    bad = []
    for k, resolved in (s.get("alerts") or s.get("known") or {}).items():
        try:
            t = datetime.strptime(k[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if resolved is False and now - t < timedelta(days=pcs_watch.ALERT_DAYS):
            bad.append(f"PCS{k.split('|')[1]} 警報")
    day = s.get("day") or {}
    if day.get("date") == now.date().isoformat():
        bad += [f"PCS{p} 停止の可能性（{t}）" for p, t in (day.get("stopped") or {}).items() if t != "再開"]
    samples = (day.get("samples") or []) if day.get("date") == now.date().isoformat() else []
    if samples:
        t, vals = samples[-1]
        total = sum(v or 0 for v in vals.values())
        txt = (f"今日 {total:.1f}kWh（" + "・".join(f"PCS{p} {v:g}" for p, v in sorted(vals.items()))
               + f"）{t} 時点")
    elif 6 <= now.hour < 19:
        txt = "今日の値はまだありません（30 分ごとに取得）"
    else:
        txt = "夜間（発電なし）"
    if bad:
        return [("PCS", NG, txt + "\n" + "・".join(bad))]
    return [("PCS", OK, txt)]


def box_items(now):
    import boxenv
    rs = [r for r in boxenv.rows(now - timedelta(minutes=boxenv.FRESH_MINUTES)) if r[0] <= now]
    state = boxenv.load_state()
    if not rs:
        return [("箱", NA, "新しい値がありません")]
    t, cpu, temp, hum, name = rs[-1]
    if temp is None:
        return [("箱", NG if state.get("hot") else OK, f"センサーなし・Pi の CPU {cpu:.0f}℃")]
    out = boxenv.outdoor_at(t, boxenv.load_outdoor())
    td = boxenv.dewpoint(temp, hum)
    risk = boxenv.dew_risk(temp, hum, out)
    txt = f"{temp:.0f}℃・湿度 {hum:.0f}%・" + ("⚠ 結露の心配" if risk else "結露の心配なし")
    if td is not None:
        txt += f"（露点 {td:.0f}℃" + (f"・外 {out:.0f}℃" if out is not None else "") + "）"
    lvl = NG if state.get("hot") else WARN if (state.get("wet") or risk) else OK
    return [("箱", lvl, txt)]


def error_items(now):
    import errlog
    items = (_load(errlog.OUT, {}) or {}).get("items", [])
    today = [i for i in items if i.get("t", "").startswith(now.strftime("%Y-%m-%d")) and not i.get("ok")]
    if today:
        return [("今日の異常", WARN, f"{len(today)} 件（最後 {today[0]['t'][11:16]}：{today[0]['text'][:40]}）")]
    return [("今日の異常", OK, "なし")]


def build(now=None):
    now = now or datetime.now()
    items = []
    pi, alive = pi_items(now)
    items += pi[:1]
    for f in (camera_items, pcs_items, box_items):
        try:
            items += f(now)
        except Exception as e:
            items.append((f.__name__.split("_")[0], NA, f"取得できません（{type(e).__name__}）"))
    items += pi[1:]
    try:
        items += error_items(now)
    except Exception:
        pass
    worst = NG if any(i[1] == NG for i in items) else WARN if any(i[1] == WARN for i in items) else OK
    head = {OK: "すべて正常", WARN: "確認したいことがあります", NG: "異常があります"}[worst]
    return {"updated": f"{now:%Y-%m-%d %H:%M}", "level": worst, "head": head,
            "items": [{"name": n, "level": l, "text": t} for n, l, t in items]}


def boot_reason(boot, alerts=NET_ALERTS):
    """起動の理由。毎晩の電源断・回線の見張りの再起動・原因不明 のどれか。"""
    hm = boot.hour * 60 + boot.minute
    if 2 * 60 + 50 <= hm <= 3 * 60 + 20:
        return "毎晩の電源断"
    lo, hi = f"{boot - timedelta(minutes=20):%Y-%m-%d %H:%M}", f"{boot + timedelta(minutes=5):%Y-%m-%d %H:%M}"
    for path in alerts:
        try:
            with open(path, encoding="utf-8") as f:
                if any("再起動します" in l and lo <= l[:16] <= hi for l in f):
                    return "回線の見張り"
        except OSError:
            pass
    return "原因不明"


def track_boot(path=PI_STATUS, boots=BOOTS, alerts=NET_ALERTS, record=None):
    """Pi の起動時刻が変わっていたら記録する。予定外（原因不明）ならエラー履歴にも残す。"""
    boot = _t((_load(path, {}) or {}).get("boot"))
    if not boot:
        return None
    last = None
    try:
        with open(boots, encoding="utf-8") as f:
            for l in f:
                last = json.loads(l)
    except (OSError, ValueError):
        pass
    lb = _t(last.get("boot")) if last else None
    if lb and abs((boot - lb).total_seconds()) <= 180:     # 同じ起動（計算の誤差 1〜2 分）
        return None
    reason = boot_reason(boot, alerts)
    with open(boots, "a", encoding="utf-8") as f:
        f.write(json.dumps({"boot": f"{boot:%Y-%m-%d %H:%M}", "reason": reason}, ensure_ascii=False) + "\n")
    if reason == "原因不明" and last is not None:          # 初めての記録は数えない
        if record is None:
            import errlog
            record = errlog.record
        record("再起動", f"予定外の再起動（{boot:%m/%d %H:%M} 起動・原因不明：固まった・停電・手動など）",
               when=boot)
    return reason


def ack_boot(when=None, now=None, boots=BOOTS):
    """予定外の再起動を「確認済み」にして、⚠️・日報・今日の異常から外す。外した起動時刻の一覧を返す。
    when（"YYYY-MM-DD HH:MM"）が無ければ直近 24 時間の全部。"""
    import errlog
    now = now or datetime.now()
    try:
        with open(boots, encoding="utf-8") as f:
            rows = [json.loads(l) for l in f if l.strip()]
    except (OSError, ValueError):
        return []
    done = []
    for b in rows:
        t = _t(b.get("boot"))
        if t and b.get("reason") == "原因不明" and (b["boot"] == when if when else t >= now - timedelta(hours=24)):
            b["reason"] = "確認済み"
            done.append(b["boot"])
    if done:
        with open(boots + ".tmp", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(b, ensure_ascii=False) + "\n" for b in rows)
        os.replace(boots + ".tmp", boots)
        errlog.ack("再起動", done, "再起動（自分で行ったもの・確認済み）")
    return done


def unplanned_boots(since, boots=BOOTS):
    """since 以降の予定外（原因不明）の起動時刻の一覧。"""
    out = []
    try:
        with open(boots, encoding="utf-8") as f:
            for l in f:
                b = json.loads(l)
                t = _t(b.get("boot"))
                if t and t >= since and b.get("reason") == "原因不明":
                    out.append(t)
    except (OSError, ValueError):
        pass
    return out


def write(data, out=OUT):
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, out)


if __name__ == "__main__":
    if "--ack" in sys.argv:
        arg = sys.argv[sys.argv.index("--ack") + 1:]
        got = ack_boot(arg[0] if arg else None)
        write(build())                                     # 「今の状態」にもすぐ反映する
        print("確認済みにしました: " + "・".join(got) if got else "対象の再起動がありません")
        sys.exit(0 if got else 3)
    d = build()
    if "--print" in sys.argv:
        mark = {OK: "✅", WARN: "⚠️", NG: "❌", NA: "ー"}
        print(f"{d['head']}（{d['updated']} 時点）")
        for i in d["items"]:
            print(f"{mark[i['level']]} {i['name']}  {i['text']}")
    else:
        write(d)
        try:
            track_boot()
        except Exception as e:
            print(f"起動の記録に失敗: {e}")
        try:
            track_health(datetime.now())
        except Exception as e:
            print(f"健康記録に失敗: {e}")
