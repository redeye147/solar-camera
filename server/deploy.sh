#!/bin/bash
# Raspberry Pi から ConoHa へサーバー側スクリプト（server/）と閲覧サイトの画面
# （index.html / monthly.html / power.html / photo.html / report.html / errors.html）を配置する。
#   cd ~/solar && server/deploy.sh
# - 初回のみ、既存の daily_report.py から Gmail 認証情報を取り出して
#   ~/.solar_mail.conf (chmod 600) を作る（パスワードは表示しない）
# - 既存のスクリプトは ~/backup_日時/ に写しを取ってから入れ替える（新しい順に5個まで残す）
# - 新しいファイルはまず ~/.deploy_new/ に全部送り、そろってから一度に置き換える（mv）。
#   SIM は遅く送るのに数十秒かかるので、途中で cron（毎時の check_rpi.py など）が動いても
#   古いか新しいどちらかのファイルが必ずある
#   元に戻すとき: ConoHa で cp -p ~/backup_日時/*.py ~/
set -euo pipefail
cd "$(dirname "$0")/.."
eval "$(python3 -c "import config;print(f'H={config.CONOHA_USER}@{config.CONOHA_HOST} K={config.SSH_KEY} W={config.CONOHA_REMOTE_BASE}')")"
SSH_OPTS=(-i "$K" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)

ssh "${SSH_OPTS[@]}" "$H" 'bash -s' <<'REMOTE'
set -e
cd ~
if [ ! -f .solar_mail.conf ] && [ -f daily_report.py ]; then
  python3 - <<'PY'
import json, os, re
src = open(os.path.expanduser("~/daily_report.py")).read()
g = lambda k: re.search(rf'^{k}\s*=\s*["\'](.*?)["\']', src, re.M).group(1)
p = os.path.expanduser("~/.solar_mail.conf")
fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({"user": g("GMAIL_USER"), "password": g("GMAIL_PASS"), "to": g("TO_ADDR")}, f)
print("メール設定を作成しました: ~/.solar_mail.conf（既存の daily_report.py から）")
PY
fi
test -f .solar_mail.conf || { echo "~/.solar_mail.conf がありません（server/mail.conf.example 参照）"; exit 1; }
b=backup_$(date +%Y%m%d_%H%M%S); mkdir -p "$b"
for f in perf.py line_now.py power_hourly.py timelapse.py status_page.py boxenv.py camlist.py errlog.py mailer.py check_rpi.py daily_report.py mieloop.py line_daily_report.py line_monthly_report.py line_api.py pcs_watch.py; do
  if [ -e "$f" ]; then cp -p "$f" "$b/"; fi
done
echo "既存スクリプトの退避先: ~/$b"
rm -rf .deploy_new .deploy_web && mkdir -p .deploy_new .deploy_web
# 退避先は新しい順に5個だけ残す（deploy.sh が作る backup_年月日_時分秒 だけが対象）
old=$(ls -1d backup_????????_?????? 2>/dev/null | sort | head -n -5)
if [ -n "$old" ]; then
  echo "$old" | xargs rm -rf
  echo "古い退避先を削除: $(echo $old)"
fi
REMOTE

scp "${SSH_OPTS[@]}" server/mailer.py server/check_rpi.py server/daily_report.py \
    server/mieloop.py server/line_daily_report.py server/mieloop_archive.py \
    server/line_monthly_report.py server/line_api.py server/pcs_watch.py server/camlist.py \
    server/errlog.py server/boxenv.py server/status_page.py server/timelapse.py server/power_hourly.py server/line_now.py server/perf.py server/richmenu.png "$H":.deploy_new/
scp "${SSH_OPTS[@]}" index.html monthly.html power.html photo.html report.html errors.html status.html timelapse.html menu.html nav.js "$H":.deploy_web/   # 閲覧サイトの画面
# 全部届いてから置き換える（同じディスクの中の mv は一瞬で、途中の状態ができない）
ssh "${SSH_OPTS[@]}" "$H" "cd ~ && mv -f .deploy_new/* ~/ && mv -f .deploy_web/* '$W/' && rmdir .deploy_new .deploy_web"
# LINE 日報と異常ログのメールを毎日 20:05 に送る（20:00 の写真が届いてから）。
# みえるーぷのデータの保存（20:15）と月報（毎月1日 20:05）の行も無ければ追加する。
# LINE 日報の行が無ければ追加し、両方の時刻を 20:05 にそろえる（何度実行しても同じ結果）
ssh "${SSH_OPTS[@]}" "$H" 'bash -s' <<'CRON'
cur=$(crontab -l 2>/dev/null)   # 先に全部読んでから書き込む（他の行を消さないため）
echo "$cur" | grep -q line_daily_report.py || \
  cur="$cur"$'\n'"5 20 * * * /usr/bin/python3 /home/solar/line_daily_report.py >> /home/solar/line_daily_report.log 2>&1"
echo "$cur" | grep -q mieloop_archive.py || \
  cur="$cur"$'\n'"15 20 * * * /usr/bin/python3 /home/solar/mieloop_archive.py >> /home/solar/mieloop_archive.log 2>&1"
echo "$cur" | grep -q pcs_watch.py || \
  cur="$cur"$'\n'"*/30 4-20 * * * /usr/bin/python3 /home/solar/pcs_watch.py >> /home/solar/pcs_watch.log 2>&1"
echo "$cur" | grep -q status_page.py || \
  cur="$cur"$'\n'"*/5 * * * * /usr/bin/python3 /home/solar/status_page.py >> /home/solar/status_page.log 2>&1"
echo "$cur" | grep -q timelapse.py || \
  cur="$cur"$'\n'"25 20 * * * /usr/bin/python3 /home/solar/timelapse.py >> /home/solar/timelapse.log 2>&1"
echo "$cur" | grep -q line_monthly_report.py || \
  cur="$cur"$'\n'"5 20 1 * * /usr/bin/python3 /home/solar/line_monthly_report.py >> /home/solar/line_monthly_report.log 2>&1"
printf '%s\n' "$cur" | grep -v '^$' \
  | sed -E '/daily_report\.py/ s/^[0-9*,\/-]+[[:space:]]+[0-9*,\/-]+[[:space:]]/5 20 /' \
  | sed -E '/pcs_watch\.py/ s/^[0-9*,\/-]+[[:space:]]+[0-9*,\/-]+[[:space:]]/*\/30 4-20 /' \
  | sed -E '/line_monthly_report\.py/ s/^[0-9*,\/-]+[[:space:]]+[0-9*,\/-]+[[:space:]]+[0-9*,\/-]+[[:space:]]/5 20 1 /' | crontab -
crontab -l | grep -E 'daily_report.py|mieloop_archive.py|line_monthly_report.py|pcs_watch.py|status_page.py|timelapse.py' | sed 's/^/  cron: /'
CRON
# 発電量グラフ（power.html）のデータを、保存済みの CSV から作っておく（毎日 20:15 にも更新）
ssh "${SSH_OPTS[@]}" "$H" 'cd ~ && [ -f archive/mieloop_daily.csv ] && python3 mieloop_archive.py --chart || true'
# Pi 側: 箱の温度・湿度の測定を 5 分ごとに（cron に無ければ追加。何度実行しても1行だけ）
python3 box_env.py --install | sed 's/^/  Pi の cron: /'
# 1 時間ごとの発電量: 今日の分と、過去 30 日でまだ無い日（初回は 30 日分を取る。2 回目からは足りない日だけ）
ssh "${SSH_OPTS[@]}" "$H" 'python3 power_hourly.py --backfill 30 && python3 power_hourly.py' 2>&1 | sed "s/^/  /"
# タイムラプス（GIF）: Pillow が無ければ案内だけ（root で apt install -y python3-pil）
ssh "${SSH_OPTS[@]}" "$H" 'python3 -c "import PIL" 2>/dev/null && python3 timelapse.py | sed "s/^/  タイムラプス: /" || echo "  タイムラプス: Pillow がありません。ConoHa に root で入り apt install -y python3-pil"'
echo "配置完了。動作確認:"
ssh "${SSH_OPTS[@]}" "$H" 'cd ~ && python3 check_rpi.py && python3 status_page.py && python3 status_page.py --print'
