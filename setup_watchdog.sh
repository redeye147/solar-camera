#!/bin/bash
# Pi のハードウェア・ウォッチドッグ（番犬）を有効にする（何度実行しても同じ結果）。
#   Pi が完全に固まって、OS からの合図が 15 秒来なくなったら、チップが強制的に再起動する。
#   合図は systemd が 15 秒の半分ごとに出す（Pi Zero のチップは 15 秒より長くできない）。
#   再起動のときにも同じ番犬を使い、シャットダウンが 2 分で終わらなければ強制的に再起動する。
#
# 使い方: sudo ./setup_watchdog.sh          有効にする
#         sudo ./setup_watchdog.sh --undo   元に戻す
#         ./setup_watchdog.sh --status      今の状態を表示する
set -euo pipefail
CONF_DIR=/etc/systemd/system.conf.d
CONF=$CONF_DIR/watchdog.conf

status() {
  echo "番犬のデバイス: $(ls /dev/watchdog 2>/dev/null || echo 'なし（再起動すると出る）')"
  echo "systemd の設定: $(systemctl show -p RuntimeWatchdogUSec --value 2>/dev/null)（0 なら無効）"
}

case "${1:-}" in
  --status) status; exit 0 ;;
  --undo)
    rm -f "$CONF"
    systemctl daemon-reexec
    echo "元に戻しました（番犬は使わない）"; status; exit 0 ;;
esac

[ "$(id -u)" = 0 ] || { echo "sudo を付けて実行してください: sudo $0"; exit 1; }
if ! touch /etc/.wd_test 2>/dev/null; then
  echo "SD カードが読み取り専用です（毎晩 2:40〜3:10 の電源断の準備中）。3:10 以降にもう一度実行してください"; exit 1
fi
rm -f /etc/.wd_test

# チップの番犬を使えるようにする（Raspberry Pi OS では普通は最初から有効。念のため書いておく）
for cfg in /boot/firmware/config.txt /boot/config.txt; do
  if [ -f "$cfg" ]; then
    grep -q '^dtparam=watchdog=on' "$cfg" || echo 'dtparam=watchdog=on' >> "$cfg"
    break
  fi
done

mkdir -p "$CONF_DIR"
cat > "$CONF" <<'EOF'
# setup_watchdog.sh が作成。Pi が固まったら 15 秒で強制的に再起動する
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
EOF
systemctl daemon-reexec
echo "有効にしました（固まって 15 秒合図が無ければ再起動）"
status
