#!/usr/bin/env python3
"""毎日のレポートメール（ConoHa の cron: 5 20 * * *）。

Raspberry Pi から追記されたネットワーク異常ログ (network_alert.txt) と
通信量レポート (traffic_report.txt) があればメールし、送信後は
~/archive/ に全件を追記保存してから元のファイルを削除する。
どちらも無ければ送らない。

メールに載せる異常ログは、直近 MAIL_MAX_DAYS 日以内・最新 MAIL_MAX_LINES 件まで。
それ以外は件数だけ記載する（全件は ~/archive/network_alert.log に残る）。
"""
import os, re
from datetime import datetime, timedelta
import line_api, mailer

ALERT_FILE = "/var/www/html/solar/network_alert.txt"
TRAFFIC_FILE = "/var/www/html/solar/traffic_report.txt"
ARCHIVE_DIR = os.path.expanduser("~/archive")
SITE = "https://solar.redeye-lab.com"
MAIL_MAX_LINES = 20
MAIL_MAX_DAYS = 60
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
# 自動更新のお知らせは「旧 → 新」のコミット番号だけにする（後ろの説明文は省く）
UPDATE_RE = re.compile(r"(自動更新しました: \w+ → \w+).*")


def read(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def compact(line):
    """メール用に短くする: 日時は「月/日 時:分」、自動更新は番号だけ。"""
    line = UPDATE_RE.sub(r"\1", line)
    m = TS_RE.match(line)
    if m:
        t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        line = f"{t:%m/%d %H:%M}" + line[m.end():]
    return line


def summarize_alerts(text, now):
    """メール用に、古い行と多すぎる行を省いた本文を返す。"""
    lines = [l for l in text.splitlines() if l.strip()]
    cutoff = now - timedelta(days=MAIL_MAX_DAYS)
    recent, old = [], 0
    for l in lines:
        m = TS_RE.match(l)
        if m and datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") < cutoff:
            old += 1
        else:
            recent.append(l)
    shown = recent[-MAIL_MAX_LINES:]
    hidden = len(recent) - len(shown)
    notes = []
    if hidden:
        notes.append(f"ほか {hidden} 件は省略（最新 {MAIL_MAX_LINES} 件のみ表示）")
    if old:
        notes.append(f"{MAIL_MAX_DAYS} 日より前の {old} 件は省略")
    body = "\n".join(compact(l) for l in shown)
    if notes:
        body += "\n※ " + " / ".join(notes) + "。全件はサーバーの ~/archive/network_alert.log に保存"
    return f"【異常ログ】{len(lines)} 件\n{body}\n"


GAP_RE = re.compile(r"断 (\d+)分")


def short_summary(text):
    """LINE 用の数行のまとめ: 何が何回あったか と、復旧したかどうかだけ。"""
    cnt, gaps, order = {}, [], []
    down = sim_down = False
    def add(k):
        if k not in cnt:
            order.append(k)
        cnt[k] = cnt.get(k, 0) + 1
    for l in text.splitlines():
        if not l.strip():
            continue
        if "インターネット断を検出" in l:
            add("回線断"); down = True
        elif "インターネット復旧" in l:
            down = False
            m = GAP_RE.search(l)
            if m:
                gaps.append(int(m.group(1)))
        elif "再起動します" in l:
            add("再起動")
        elif "予備回線(SIM)で通信できません" in l:
            add("SIM不通"); sim_down = True
        elif "予備回線(SIM)が復旧" in l:
            sim_down = False
        elif "SIM優先に切替" in l:
            add("LAN→SIM切替")
        elif "PPP 方式のまま" in l:
            add("SIM接続方式の問題")
        elif "自動更新" in l:
            add("自動更新の問題")
        elif "復旧処理" in l or "LAN優先に戻しました" in l:
            continue                       # 途中経過・元に戻ったお知らせは数えない
        else:
            add("その他")
    parts = []
    for k in order:
        p = f"{k} {cnt[k]}回"
        if k == "回線断" and gaps:
            p += f"（最長 {max(gaps)}分）"
        parts.append(p)
    lines = []
    for i in range(0, len(parts), 3):      # 1 行に 3 項目まで
        lines.append("・".join(parts[i:i + 3]))
    lines[-1] += " → ⚠️ まだ復旧していません" if (down or sim_down) else " → 自動で復旧"
    return "\n".join(lines)


def short_traffic(traffic):
    """SIM 通信量レポートを 1 行に（例: 📶 SIM 11/07〜12/06 1200MB / 3000MB（40%））。"""
    m = re.search(r"(\d\d/\d\d〜\d\d/\d\d).*?\n(\d+MB / \d+MB（\d+%）)\s*(⚠️ 80%超え|注意 50%超え)?", traffic)
    if not m:
        return traffic.strip().splitlines()[0]
    return f"📶 SIM {m.group(1)} {m.group(2)}" + (f" {m.group(3)}" if m.group(3) else "")


def archive(path, name, now):
    """元ファイルの内容を ~/archive/<name> に追記してから削除する。"""
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    with open(path, encoding="utf-8") as src, \
         open(os.path.join(ARCHIVE_DIR, name), "a", encoding="utf-8") as dst:
        dst.write(f"# ---- {now:%Y-%m-%d %H:%M} 送信分 ----\n")
        dst.write(src.read().rstrip("\n") + "\n")
    os.remove(path)


def main(now=None):
    now = now or datetime.now()
    today = now.strftime("%Y/%m/%d")
    alert, traffic = read(ALERT_FILE), read(TRAFFIC_FILE)
    if not alert and not traffic:
        print("送信なし")
        return
    # 自動更新の成功はお知らせなので、このレポートには載せない（LINE の日報に「更新 ✅」と出る）
    problems = "\n".join(l for l in alert.splitlines() if l.strip() and "自動更新しました" not in l)
    if not problems and not traffic:
        archive(ALERT_FILE, "network_alert.log", now)
        print("送信なし（自動更新の成功だけ。日報に「更新 ✅」と出る）")
        return

    body = ""                            # 日付は件名にあるので本文は中身だけ（空白行なし）
    if problems:
        body += summarize_alerts(problems, now)
    if traffic:
        body += f"{traffic}\n"
    problem = bool(problems)
    if problem:
        body += f"エラー履歴（直近30件）: {SITE}/errors.html\n"
    body += SITE
    subject = (f"[要確認] 監視カメラ 異常あり {today}" if problem
               else f"[監視カメラ] レポート {today}")

    if line_api.configured():            # LINE は数行のまとめだけ（全件はメールとエラーページ）
        short = ""
        if problems:
            summ = short_summary(problems)
            short += f"{'🔴' if '⚠️' in summ else '🟡'} 回線 {now:%m/%d}\n{summ}\n"
        if traffic:
            short += short_traffic(traffic) + "\n"
        line_api.send(short.rstrip())
    if mailer.send(subject, body):
        print("メール送信成功")
        if alert:
            archive(ALERT_FILE, "network_alert.log", now)
        if traffic:
            archive(TRAFFIC_FILE, "traffic_report.log", now)


if __name__ == "__main__":
    main()
