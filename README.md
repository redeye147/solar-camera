# solar-camera

太陽光発電所の遠隔監視カメラシステム。Raspberry Pi に接続したRTSPカメラで定期的に撮影し、ConoHa VPS上のWebサーバーへ画像を転送・公開します。

## 構成

```
                    ┌──────────── 現場（ルーター無し） / 自宅 ────────────┐
[Reolinkカメラ] ─LAN─ [USBハブ(LAN)] ─ [Raspberry Pi Zero "solarcam"] ─ [SIMドングル EC25]
 192.168.1.101(固定)                    eth0: 自宅=DHCP / 現場=192.168.1.50(固定)    │
                                        Tailscale: 100.93.198.46                    │ LTE（日本通信SIM）
                                                                                    ▼
          ┌──────────────── ConoHa VPS（solar.redeye-lab.com）────────────────┐
          │ nginx: 閲覧サイト /images /monthly、/capture → solar-trigger(:5001) │
          │ cron: check_rpi.py（毎時・撮影停止監視）/ daily_report.py（20:05）   │
          └──────────────────────────────┬──────────────────────────────────────┘
                                         ▼ Gmail（→ LINE 転送）
```

| 流れ | 仕組み |
| --- | --- |
| 定時撮影 | Pi `capture.py`（4〜20時の毎時0分）→ カメラ RTSP → ConoHa `images/` へ scp |
| 今すぐ撮影 | ブラウザ → ConoHa `/capture` → `trigger` 作成 → Pi `poll.py`（2分ごと）が撮影し、結果を `shot_result.json` に書いて `trigger` を削除 → 画面が成功・失敗を表示 |
| 転送失敗 | Pi `retry/` に退避 → `poll.py` が再送 |
| ネットワーク監視 | Pi `check_network.py`（5分ごと）→ 異常だけ ConoHa `network_alert.txt` に追記 → `daily_report.py`（20:05）がメール |
| 撮影停止監視 | ConoHa `check_rpi.py`（毎時）→ 予定の撮影が2回続けて届かなければ [緊急]、再開で [復旧] |
| 月次合成 | Pi `monthly_composite.py`（毎日21:05）→ ConoHa `monthly/` |
| 通信量 | Pi `monthly_traffic.py`（毎月7日）→ ConoHa `traffic_report.txt` → 20:05 のメール |
| 遠隔保守 | Tailscale（`ssh pi@solarcam`）。状態の一覧は `~/solar/status.sh` |
| 定期再起動 | Pi crontab `40 2 * * *` で `power_cut_prepare.sh`: SD カードを読み取り専用にしてタイマーコンセントの電源断（2:50〜2:55）を待つ。電源が切れなければ 3:10 に自分で再起動（タイマーの時計が10分進んでも20分遅れても安全）（切り替えは `setup_power_timer.sh`、旧方式は `0 3 * * *` の reboot） |

## ファイル一覧

| ファイル | 役割 |
| --- | --- |
| `capture.py` | RTSPカメラから1枚撮影し、リサイズ・JPEG圧縮してConoHaへSCP転送（複数台対応。`--all` で全台） |
| `cameras.py` | カメラの一覧（`config.py` の `CAMERAS`。無ければ従来の1台）。`python3 cameras.py` で確認 |
| `poll.py` | ConoHa上の `trigger` ファイルの有無を確認し、存在すれば手動撮影を実行 |
| `box_env.py` | 5分ごとに Pi の CPU 温度と、I2C の温湿度センサー（SHT31/SHT35・SHT40/SHT41/SHT45・BME280。つなぐだけで自動認識）の箱の温度・湿度を測り、ConoHa の `~/archive/box_env.csv` へ送る（回線断のあいだは貯めておく）。あわせて Pi の状態（起動時刻・回線・SIM の電波・今月の通信量・再送待ち）を `~/archive/pi_status.json` に送る（「今の状態」ページ用。`--status` で表示だけ）。`--print` で表示だけ、`--install` で cron 登録（`server/deploy.sh` が自動で行う）。配線: 3.3V=1番・SDA=3番・SCL=5番・GND=6番ピン。I2C は `sudo raspi-config nonint do_i2c 0` で有効化して再起動 |
| `check_network.py` | eth0の疎通を監視し、切断時にNetworkManagerで自動復旧。SIM が PPP 方式（ppp0）でつながったときは、30分ごとに QMI 方式（wwan0）へつなぎ直す（毎時0分の前後は避ける） |
| `monthly_composite.py` | 当月の毎日12:00画像をグリッド合成し、月次サマリー画像を生成 |
| `monthly_traffic.py` | SIM(wwan0)の通信量を課金期間でvnstat集計しレポート転送 |
| `conoha_ssh.py` | Python からの ConoHa への SSH/SCP をまとめた共通部品（接続を使い回して通信量を節約） |
| `mode_test.sh` / `mode_production.sh` | Wi-Fiの有効/無効切替（保守用/本番用） |
| `setup_site_network.sh` | 現場（ルーター無し）用に eth0 の予備固定IPプロファイルを作成 |
| `setup_modem_delay.sh` | ModemManager の起動を遅らせ、起動直後に SIM がつながらない問題を防ぐ |
| `setup_persistent_journal.sh` | システムのログを SD カードに残し（上限50MB）、再起動後も USB 切断・電圧低下などの原因を調べられるようにする。`--undo` で元に戻す |
| `setup_watchdog.sh` | Pi のハードウェア・ウォッチドッグを有効にする（`sudo ./setup_watchdog.sh`、1 回だけ。`--undo` で戻す、`--status` で確認）。Pi が固まって 15 秒合図が無ければ強制的に再起動。毎晩の電源断（2:50〜3:20 の起動）以外の起動は ConoHa の `status_page.py` が `~/archive/pi_boots.jsonl` に残し、回線の見張りの再起動でなければ「予定外の再起動」としてエラー履歴と日報の ⚠️ に出す |
| `power_cut_prepare.sh` | 毎日 2:40 に SD カードを読み取り専用にし、タイマーコンセントの電源断を待つ（来なければ自分で再起動） |
| `auto_update.sh` | 毎日 21:30 に GitHub の main を自動適用。更新前の健康診断・文法チェック、更新後の健康診断とログのエラー確認を行い、だめなら自動で元の版に戻す（`--install` で cron 登録、`.no_auto_update` で一時停止） |
| `setup_power_timer.sh` | crontab の毎日の再起動を `power_cut_prepare.sh` 方式に切り替える（`--revert` で元に戻す） |
| `index.html` | カメラ画像閲覧UI（日次・サムネイル・手動撮影） |
| `monthly.html` | 月次サマリー閲覧UI |
| `photo.html` | 1枚の写真を開くページ（LINE 日報の写真のリンク先。`photo.html?f=YYYYMMDD_HHMM.jpg`） |
| `report.html` | 日報の詳細ページ（LINE 日報の「詳細」ボタンの先。`report.html?d=YYYYMMDD`、データは `reports/YYYYMMDD.json`） |
| `errors.html` | エラー履歴（直近30件。「今日の詳細」と要確認メールからリンク） |
| `power.html` | 発電量グラフ（月ごとに今年・去年・過去平均を比べる棒グラフ、年ごとの同期間比較、PCS ごと）。データは ConoHa の `power_monthly.json` |
| `config.py.example` | 設定テンプレート（カメラIP/パスワード等） |
| `status.sh` | solarcam と ConoHa の状態を一覧表示 |
| `server/` | ConoHa 側のスクリプト・設定（`deploy.sh` で配置。`capture_trigger.py`・nginx・systemd は現物の写し） |
| `.gitignore` | `config.py` 等の除外設定 |

## セットアップ

### 1. リポジトリ取得

Raspberry Pi の `/home/pi/solar` は GitHub の `main` を追跡する作業フォルダーです。

```bash
git clone https://github.com/redeye147/solar-camera.git /home/pi/solar
cd /home/pi/solar
```

### 更新の反映（Mac などから）

```bash
ssh pi@solarcam 'cd ~/solar && git pull --ff-only && git log --oneline -1'
```

- Pi 上でファイルを直接編集していると `--ff-only` で止まります（上書きはしません）。その場合は `git status` で確認してください。
- `config.py`・ログ・`retry/` などは Git の管理対象外です。

### 2. 設定ファイル作成

`config.py.example` をコピーして `config.py` を作成し、各値を環境に合わせて書き換えます。

```bash
cp config.py.example config.py
nano config.py
```

設定項目：

- `CAMERA_USER` / `CAMERA_PASS` / `CAMERA_HOST` — RTSPカメラの認証情報とIP
- `CAMERA_PATH` — カメラ機種により異なるストリームパス（例: `h264Preview_01_sub`）
- `CONOHA_HOST` / `CONOHA_USER` — ConoHa VPSのIPとSSHユーザー名
- `CONOHA_REMOTE_BASE` — VPS上の画像配信ディレクトリ（例: `/var/www/html/solar`）
- `SSH_KEY` — Raspberry Pi → ConoHa への認証用SSH秘密鍵パス
- `GMAIL_ADDRESS` — 通知用Gmailアドレス（将来拡張用）

> ⚠️ `config.py` は `.gitignore` で除外されています。**絶対にコミットしないでください。**

### 3. 依存パッケージ

Raspberry Pi 側で以下が必要です：

```bash
sudo apt install ffmpeg python3-pil
```

ConoHa VPS 側に画像配信用のディレクトリを作成しておきます：

```bash
mkdir -p /var/www/html/solar/{images,monthly}
```

### 4. SSH鍵の配置

Raspberry Pi → ConoHa の鍵認証を有効にしておきます（`config.py` の `SSH_KEY` で指定したパス）。

### 5. cron設定例

Raspberry Pi の crontab：

```cron
# 4〜20時の毎時0分に自動撮影
0 4-20 * * * /usr/bin/python3 /home/pi/solar/capture.py >> /home/pi/solar/capture.log 2>&1

# 2分毎に手動撮影トリガーとリトライ転送
*/2 * * * * /usr/bin/python3 /home/pi/solar/poll.py >> /home/pi/solar/poll.log 2>&1

# 5分毎にネットワーク自己診断
*/5 * * * * /usr/bin/python3 /home/pi/solar/check_network.py >> /home/pi/solar/network.log 2>&1

# 毎日2:40に SD を読み取り専用にしてタイマーコンセントの電源断（2:50〜2:55）を待つ（setup_power_timer.sh で設定）
40 2 * * * sudo /home/pi/solar/power_cut_prepare.sh

# 毎日21:05に当月の月次合成を更新
5 21 * * * /usr/bin/python3 /home/pi/solar/monthly_composite.py >> /home/pi/solar/monthly.log 2>&1

# 毎月7日 01:30 に前の課金期間（7日〜翌6日）のSIM通信量レポート（要 vnstat）
30 1 7 * * /usr/bin/python3 /home/pi/solar/monthly_traffic.py >> /home/pi/solar/traffic.log 2>&1
```

### 6. 運用モード切替

- `mode_test.sh` — Wi-Fi を有効化（自宅での保守用）
- `mode_production.sh` — Wi-Fi を無効化（現場運用）

### 7. ConoHa 側スクリプト（`server/`）

| ファイル | 役割 | ConoHa の cron |
| --- | --- | --- |
| `server/check_rpi.py` | 撮影予定（4〜20時の毎時）に対し画像が2回続けて届かなければ停止アラート、再開で復旧通知。2台目からのカメラも、1台目は撮れているのに2回続けて届かなければ知らせる | `0 * * * *` |
| `server/camlist.py` | カメラの一覧（Pi が置く `cameras.json`）とファイル名の読み分け。日報・月報・停止の見張りが使う | — |
| `server/daily_report.py` | Pi から追記された異常ログ・通信量レポートを毎日メール（異常ログは直近60日・最新20件まで）。送信後は全件を `~/archive/` に追記保存して元ファイルを削除 | `5 20 * * *` |
| `server/line_daily_report.py` | LINE 用の日報メール（天気・最高/最低気温・降水量〔Open-Meteo、府馬付近の気象データ〕・発電量・PCS ごとの発電量・金額・日射量・日射量からの見込み発電量・今月累計・PCS/回線の状態・12時の写真へのリンク）。件名「[日報]」を Gmail の GAS が LINE に転送。PCS1÷PCS2 の比（直近14日の晴れの日）が去年の同時期より15%以上悪い〔PCS2 側は冬に影がかかり比が季節で変わるため〕・発電効率の低下（晴れの日が3回続けて直近30日の平常値の85%未満）・みえるーぷの警報・撮影の欠けを ⚠️ で知らせる。見込みは直近30日の「日射量→発電量」の直線近似。`--dry-run` で送らずに表示（見込みの決定係数 R² も表示） | `5 20 * * *` |
| `server/pcs_watch.py` | パワコンの停止の見張り: みえるーぷの新しい警報（毎晩の DC入力不足電圧以外）と解除、10〜15時（11〜2月は冬の朝の影を避けて 11〜15時、30分ごとの確認で 2 回続けて止まっていたら）に片方の PCS だけ発電量が90分ほぼ増えていないときに、すぐ LINE（＋記録のメール）で知らせる。`--dry-run` で警報と今日の PCS ごとの発電量を表示 | `*/30 6-18 * * *` |
| `server/errlog.py` | エラー履歴（`errors.html`、直近30件）。Pi の異常ログと、撮影停止・PCS の警報・撮影の欠けを集め、IP アドレスや回線の名前を消して `errors.json` に書く。`check_rpi.py` が毎時更新。`--print` で一覧表示 | - |
| `server/boxenv.py` | 箱の温度・湿度の判定とグラフ用データ（`/var/www/html/solar/box_env.json`、30分ごとの平均・30日分。毎時更新、`--chart` で今すぐ作る）。発電量ページの「箱の中の温度・湿度」に 2日・7日・30日で表示。露点（温度と湿度から計算）と外の気温（Open-Meteo、`~/archive/outdoor_temp.json`）も表示し、湿度 90% 以上・露点との差 3℃ 未満・外気が露点より低い、のどれかが 1 時間続くと「結露の心配」で通知。日報の 🌡 行に「結露注意 N時間」。check_rpi.py が毎時呼び、箱 55℃以上・湿度 90%以上が1時間・（センサーが無いときは）CPU 75℃以上で LINE に [要確認]、戻ったら [復旧]。日報に「🌡 箱 25℃/15℃・湿度 最高35%」（センサーが無ければ「🌡 Pi 最高（CPU）」）の1行 |
| `server/status_page.py` + `status.html` | 「今の状態」ページ（LINE メニュー左上）。5 分ごと（cron）に Pi の連絡・カメラ・PCS・箱・回線・SIM 通信量・今日の異常をまとめて `/var/www/html/solar/status.json` に書く。Pi から 15 分以上連絡が無いと ❌。`--print` で表示だけ |
| Pi の健康記録 | `box_env.py` が SD カードの空き・読み書きエラー・メモリ・負荷も送り、`status_page.py` が電波と一緒に 10 分ごとに `~/archive/pi_health.csv` に残す（180 日分）。「今の状態」に SDカード・Piの余裕 と電波のグラフ（直近 7 日）を出す。電圧不足は、Pi Zero に見つける部品が無いので入れていない |
| 再起動の確認済み | エラーのページ（errors.html）の「自分で再起動した」（暗証番号は写真の削除と同じ）か、ConoHa の `python3 ~/status_page.py --ack`（直近 24 時間の分）で、予定外の再起動を ⚠️・日報・今日の異常から外す。受け口は `capture_trigger.py` の `/capture/ack`（反映には root での入れ替えが必要） |
| `nav.js` | 閲覧サイトの全ページ共通の上のバー（← 戻る・🏠 メニュー・✕ 閉じる）。LINE の中のブラウザで閉じる・戻るができないことがあるため。閉じるはスマホだけに出る |
| `server/line_api.py` | ConoHa から LINE（Messaging API）へ直接送る。`~/.solar_line.conf`（chmod 600、`--setup` で作成）があるときだけ使い、日報・月報は LINE へ直接、異常ログ・撮影停止/復旧はメールと LINE の両方へ。設定が無ければ今までどおりメール → GAS。`--test` で送信テスト、`--richmenu` でトーク画面の下のメニュー（`server/richmenu.png`：カメラ・発電量グラフ・エラー・今日の詳細）を設定。異常ログは LINE には「何が何回・復旧したか」の数行だけ送り、全件はメールとエラーページ | - |
| `menu.html` | パソコン用の入口ページ（https://solar.redeye-lab.com/menu.html）。最新の写真・今の状態の一覧と、各ページ（今の状態・カメラ・発電量グラフ・エラー・今日の詳細・タイムラプス・月の合成写真）へのボタン。5 分ごとに読み直す |
| `server/capture_trigger.py` | 「今すぐ撮影」・**写真の削除**・LINE の「今すぐ通知」の受け口（solar-trigger.service・root 所有で deploy.sh では配置しない）。カメラのページで写真を選び「🗑 この写真を削除」→ 確認の画面で暗証番号 → `~/trash/` に移す（30 日で消える。`--restore 名前` で戻す）。暗証番号は `--set-pin` で決める。5 回続けて間違えると 15 分受け付けない |
| `server/power_hourly.py` | 発電量グラフのページのいちばん上「1 時間ごとの発電量」（4〜20 時）。みえるーぷの 1 時間ごとの CSV（type=hour：発電量・金額・日射計）から `/var/www/html/solar/hourly/YYYYMMDD.json` を書く。pcs_watch.py が 30 分ごとに更新。`--backfill 30` で過去の日も |
| `server/perf.py` | 発電量グラフのページの「PCS2 側の影などによる損失」「時間ごとの PCS1 と PCS2」「性能比」（`perf.json`）。mieloop_archive.py が毎日 20:15 に呼ぶ。損失は月ごとの PCS1 − PCS2（同じ容量のため）、性能比は 1 時間ごとの日射計の値から（2026-05-04 以降。過去の分は毎晩 60 日ずつ集める）。容量は `python3 ~/perf.py --kwp 50.4` で保存（無ければ、いちばん良い月を 100% とする）。`--print` で表示だけ |
| `server/line_now.py` | LINE のメニュー「今すぐ通知」。押した人にだけ、その時点の発電量・金額・天気・箱の温湿度・異常・最新の写真のリンクを返事する（応答メッセージなので無料枠に数えない）。LINE の Webhook → `/capture/line`（capture_trigger.py が Channel secret で署名を確かめる）→ このスクリプト。準備は `line_api.py --webhook`（1 回だけ）と `line_api.py --richmenu`。`--print` で送らずに確認 |
| `server/timelapse.py` + `timelapse.html` | 定点撮影の GIF（毎日 20:25）。1 日分＝その日の 4〜20 時の毎時の写真（`timelapse/YYYYMMDD.gif`、90 日分残す）、1 か月分＝毎日 15 時の写真（`timelapse/YYYYMM.gif`、月の途中は途中まで）。月報に 1 か月分のリンク、日報の詳細ページに 1 日分を表示。ConoHa に Pillow が要る（root で `apt install -y python3-pil`） |
| `server/line_monthly_report.py` | LINE 用の月報（毎月1日に前の月の分）: 発電量・金額・過去3年の同じ月との比較・PCS ごと・日射量〔Open-Meteo〕と雨の日数・エラーの種類と回数・考察（数字から決まった規則で作る文）。エラーは多い順に3種類まで。`--dry-run`・`--month YYYY-MM` | `5 20 1 * *` |
| `server/mieloop_archive.py` | みえるーぷの日別データ（発電量・金額・日射量・気温・PCS ごとの発電量）を `~/archive/mieloop_daily.csv` に保存（みえるーぷの古いデータは消えていくため）。毎日直近7日を取り直す。初回は `--backfill` で残っている過去の分を1年ずつさかのぼって保存。あわせて発電量グラフ用の `power_monthly.json` を作る（`--chart` でそれだけ作り直す） | `15 20 * * *` |
| `server/mieloop.py` | みえるーぷ（発電所の監視サービス）にログインし、日別 CSV（発電量・金額・日射量・気温）と警報一覧を取得。ログイン情報は `~/.solar_mieloop.conf`（chmod 600、リポジトリ外） | — |
| `server/mailer.py` | 共通のメール送信。認証情報は `~/.solar_mail.conf`（chmod 600、リポジトリ外） | — |

Raspberry Pi から配置する（既存スクリプトは `~/backup_日時/` に退避。初回は既存の `daily_report.py` から `~/.solar_mail.conf` を作成）:

```bash
cd ~/solar && server/deploy.sh
```

通知の設定確認（テストメール送信）は ConoHa で `python3 ~/check_rpi.py --test`。

## 動作概要

### 自動撮影フロー（`capture.py`）

1. ffmpeg + RTSPでカメラから1フレームを取得（カメラが一時的に応答しないときは15秒待って最大3回まで撮り直し。ファイル名の時刻は撮影開始時刻で固定）
2. PIL でリサイズ（横1280px）、品質を段階的に下げて60KB以下に圧縮
3. `YYYYMMDD_HHMM.jpg` のファイル名でConoHaへSCP転送
4. 転送成功後、ローカル一時ファイルを削除（失敗時は `retry/` に退避し `poll.py` が再送）
5. ログ（`capture.log`）は各行に時刻付き。カメラのパスワードは伏せ字

### 手動撮影トリガー（`poll.py`）

1. ConoHa上の `trigger` ファイル存在を確認
2. あれば `capture.py` を実行し、`trigger` を削除
3. 手動分は分が `00` 以外になるため、UI上で「手動」ラベル表示
4. 「今すぐ撮影」は全部のカメラを撮る（一部だけ失敗したときは「一部のカメラが応答しません」）

### カメラを増やす（PoE ハブにつなぐ）

1. カメラを PoE ハブにつなぎ、ルーターで IP アドレスを固定する（DHCP の固定割り当て）
2. Pi の `config.py` に `CAMERAS` を書く（1台目も書く。`config.py.example` 参照）
   ```python
   CAMERAS = [
       {"name": "全体", "host": "192.168.1.10"},
       {"name": "西側", "host": "192.168.1.11", "hours": [10, 13, 15]},
   ]
   ```
3. `python3 cameras.py` で一覧、`./status.sh` でカメラに届くか、`python3 capture.py --all` で試し撮り
4. 写真は1台目が `YYYYMMDD_HHMM.jpg`（従来どおり）、2台目からは `YYYYMMDD_HHMM_2.jpg`。
   カメラの名前と撮る時刻は Pi が ConoHa の `cameras.json` に置き、写真のページ（カメラの切り替えボタン）・
   日報（カメラごとの 📷 の行）・月報（カメラごとの撮影の欠け）・停止の見張りが自動で使う

### ネットワーク構成

NetworkManager の route metric で出口を決めます（小さいほど優先）。

| 接続 | デバイス | metric | 役割 |
| --- | --- | --- | --- |
| `eth0-auto` | USB LAN (eth0) | 600 | 優先。自宅ではルーター経由で通信し SIM を節約 |
| `nihontsushin` (gsm) | SIMドングル (wwan0) | 700 | 予備。現場（eth0 はカメラ用でゲートウェイ無し）では自動的にこちら |

```bash
sudo nmcli connection modify nihontsushin ipv4.route-metric 700 && sudo nmcli connection up nihontsushin
sudo nmcli connection modify eth0-auto ipv4.never-default no ipv4.route-metric 600 && sudo nmcli device reapply eth0
```

- LAN のゲートウェイはあるのにインターネットに出られないとき（ルーター/回線障害）は、`check_network.py` が eth0 の metric を 900 に下げて SIM に切り替え、LAN が戻れば 600 に戻します。
- SIM の接続設定は特定のポート名に固定しない（`sudo nmcli connection modify nihontsushin connection.interface-name ""`）。モデムの見え方が変わってもつながるようにするため。
- モデム（SIM）側の metric 変更は `nmcli device reapply` では反映されず、SIM の経路が消えることがあるため、必ず `nmcli connection up` で張り直すこと。

### 自動更新（`auto_update.sh`）

現場の Pi は毎日 21:30 に GitHub の `main` を自動で取り込む。止まって現地に行くことにならないよう、次の順で安全を確かめる。

1. 一時停止ファイル `~/solar/.no_auto_update` があれば何もしない（大きな変更の前に `touch`、終わったら `rm`）
2. 更新前の健康診断（インターネット・ConoHa・カメラ・Tailscale）。異常があれば更新しない
3. 新しい版の文法チェック（Python・sh）。誤りがあれば更新しない
4. 適用後、約6分待って（check_network・poll が新しいコードで動く）健康診断とログの Traceback を確認。だめなら元の版に戻す
5. `server/`・画面のファイルが変わっていれば ConoHa へ配置
6. 結果（更新・見送り・巻き戻し）は異常通知として 20:05 のメールに載る

自動で更新するのはリポジトリのファイルだけ。crontab・NetworkManager・systemd などのシステム設定は手動で行う。

```bash
cd ~/solar && ./auto_update.sh --install   # cron に登録（30 21 * * *）
tail ~/solar/update.log                    # 実行の記録
```

### 現場（ルーター無し）での eth0 固定IP

現場には DHCP を配るルーターが無いため、Pi とカメラの両方に固定IPが必要です。

| 機器 | 自宅（ルーターあり） | 現場（ルーター無し） |
| --- | --- | --- |
| Pi の eth0 | `eth0-auto`（DHCP、優先度10） | DHCP が30秒で失敗すると `eth0-site`（固定IP・ゲートウェイ無し）に自動切替 |
| カメラ | 固定IP（カメラ側で設定） | 同じ固定IP |

```bash
./setup_site_network.sh 192.168.1.50/24   # ルーターの DHCP 割当範囲外の空きアドレス
```

- カメラ（Reolink）はアプリ／Web設定で DHCP → 静的（固定）IP に変更し、`config.py` の `CAMERA_HOST` と一致させる。
- Pi とカメラの固定IPは、自宅ルーターの DHCP 割当範囲の外にすること（重複防止）。
- `eth0-site` で動作中は、`check_network.py` の復旧処理は LAN（DHCP）を張り直さない。
- 自宅に戻してケーブルを挿し直すと、`eth0-auto`（DHCP）が優先して使われる。

> Tailscale のノードは管理画面で **Disable key expiry** にしておくこと（既定の180日で期限切れになり遠隔接続できなくなる）。

### ネットワーク自己復旧（`check_network.py`）

1. 1.1.1.1 / 8.8.8.8 への ping で「インターネットに出られるか」を判定（約15秒の猶予で瞬断は無視）
2. LAN だけ不通で SIM が生きていれば、eth0 の metric を下げて SIM に切替（LAN 復帰で自動的に戻す）
3. どの経路でも出られないときは段階的に復旧: SIM再接続 → ModemManager再起動 → モデムリセット → LAN再接続
   - 起動時に ModemManager が QMI ポート（`cdc-wdm0`）を取りこぼし、AT ポート（`ttyUSB2`）だけで認識してデータ接続できないことがある（EC25）。ModemManager の再起動で直る
- 予備回線（SIM）の健康診断: LAN で通信中も毎回 SIM 経由の疎通を確認し、だめなら SIM だけ復旧（30分に1回まで）して異常・復旧を通知
- `setup_modem_delay.sh`: ModemManager の起動を30秒遅らせ（systemd drop-in）、起動直後の QMI ポート取りこぼし自体を防ぐ（一度実行すればよい）
- `setup_persistent_journal.sh`: システムのログを再起動後も残す（上限50MB）。再起動・停止の原因は `journalctl --list-boots` で起動を選び、`journalctl -b -1 -k`（1つ前の起動のカーネルログ）などで調べる
- 起動から10分以内に検出して自動で直った断・SIM不調は記録（`network.log`）だけで通知しない（毎日3時の再起動直後は SIM がつながらないことが多く、ModemManager 再起動で直るため）。10分を過ぎても直らなければ通知
4. 復旧できない状態が `NET_REBOOT_AFTER_RUNS` 回（既定6回=30分）続くごとに再起動
5. 異常（断の検出・復旧、SIM切替、再起動）だけを `network_alert.txt` に記録し、まだ送っていない行だけを ConoHa の `network_alert.txt` に追記（ConoHa の `daily_report.py` が毎日 20:05 にメールし、送信後に消す）
6. 経路変更（ケーブル抜き差しなど）は異常ではないので `network.log` に記録するだけ

### 月次サマリー（`monthly_composite.py`）

- 当月の各日12:00画像を6列のグリッド合成し、`YYYYMM.jpg` として生成・転送（毎日実行で途中経過を更新）

### SIM通信量レポート（`monthly_traffic.py`）

- vnstat の日別データから wwan0 の通信量を b-mobile の課金期間（既定: 7日〜翌月6日、`BILLING_START_DAY`）で集計し、上限（既定1000MB）に対する使用率を `traffic_report.txt` として転送
- `monthly_traffic.py --current` で今期の途中経過と期間末の見込みを表示（転送はしない）

### ConoHa への接続の使い回し（`conoha_ssh.py`）

- 新しく SSH 接続するたびに鍵交換・認証で数 KB を使い、2分ごとの `poll.py` だけで月 100MB 近くになるため、最初の接続を `~/.ssh/solar-conoha.sock` として最大5分残し、次からはその中を通す（OpenSSH の ControlMaster）
- 回線の切り替え（LAN⇔SIM）や断のあとは `check_network.py` が古い接続を閉じる。使い回しで失敗したときも、その場で閉じて新しい接続でやり直す
- 通信量を増やさないよう、生存確認のパケット（ServerAlive）は使わない
- 使い回し中か確認: `ssh -o ControlPath=~/.ssh/solar-conoha.sock -O check x`（`Master running` と出れば使い回し中）
- `status.sh`・`server/deploy.sh`・`auto_update.sh` の健康診断は回数が少ないので、毎回新しく接続する

## 使い方の説明書（家族など見る人向け）

`docs/guide.html`（印刷用 `docs/guide.pdf`、A4 2 枚）: LINE の友だち追加（QR コードを貼る欄あり）、LINE に届くもの、メニュー、パソコン用の入口ページ `menu.html` と各ページ、困ったとき。

## 現地の保守メモ（箱に入れる紙）

`docs/maintenance.html`（印刷用 `docs/maintenance.pdf`、A4 2 枚）: 箱の中の配置・つながり・タイマーの設定・ネットワーク・センサーの配線・毎日の動き・現地で困ったとき・点検の記録。パスワードは書かない。機器や設定を変えたら直して印刷し直す。

## 保守記録

現地の機器やデータに関わる出来事。データを見るときに参照する。

| 日付 | 内容 |
|---|---|
| 2026-05-04 | 日射計（PCS1 側のパネル）を付け直し。それまでは当初の位置から大きくずれて、パネル面より少し下にぶら下がっていた → パネル上部へ。**これより前の日射量は日差しを正しく受けておらず値が小さい**（例: 2025-11-16 は 44.6 kWh で 21.8 W/m²、2026-12-01 は 46.4 kWh で 172 W/m²）。発電量には影響なし。日射量を年をまたいで比べるときは 2026-05-04 以降だけを使う |
| 2026-11-28 | 予備 SD カードを `rpi-clone` で更新（約41分）。稼働中に USB ハブへカードリーダーを挿すと、ハブごと LAN・SIM・カメラが落ち、Pi の再起動では直らず電源の入れ直しで復旧した → カードリーダーは電源を切ってから挿す |
| 2026-11-30 | タイマーコンセントを 2:50 OFF / 2:55 ON（毎日・AUTO）に設定。2026-12-01 の朝から電源断を確認（起動 2:55） |
| 2026-12-01 | PCS1÷PCS2 の比を調査（2台は同じ容量）。2024〜2025年は夏 1.0 前後・冬 1.5〜1.9（冬の影）。2026年は春から1年中 6〜8% 悪化し、9〜10月は去年の 1.35〜1.4 倍（雑草の影の可能性）、12/1 は 2.44。現地確認（雑草・汚れ・木）と保守会社による PCS2 の列ごとの点検を検討 |

## ライセンス

個人利用前提のため未指定。
