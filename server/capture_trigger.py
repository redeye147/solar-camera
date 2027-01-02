#!/usr/bin/env python3
"""「今すぐ撮影」ボタン・「写真の削除」・LINE の「今すぐ通知」の受け口（ConoHa: systemd の solar-trigger.service で常駐）。

nginx の /capture → 127.0.0.1:5001/capture（前方一致なので /capture/delete もここへ来る）。
  POST /capture          トリガーファイルを作る。Raspberry Pi の poll.py（2分ごと）が見つけて撮影し、消す
  GET  /capture_status   トリガーが残っているか
  POST /capture/delete   写真を 1 枚削除する（{"file": "20261231_1510.jpg", "pin": "…"}）。
                         閲覧サイトにはパスワードが無いので、削除だけは暗証番号が要る。
                         消した写真は ~/trash/ に移し、TRASH_DAYS 日後に本当に消す（それまでは元に戻せる）。
  POST /capture/ack      エラーのページの「自分で再起動した」（{"t": "2027-01-02 14:53", "pin": "…"}。削除と同じ暗証番号）。
                         ~/status_page.py --ack を動かして、予定外の再起動を確認済みにする
  POST /capture/line     LINE の Webhook。署名（~/.solar_line.conf の secret）を確かめ、メニューの
                         「今すぐ通知」なら ~/line_now.py を起動して押した人に返事する
                         （返事の中身は line_now.py なので、直しても再起動は要らない）
  削除の暗証番号: 5 回続けて間違えると、15 分間は受け付けない。

  python3 capture_trigger.py --set-pin   削除の暗証番号を決める（~/.solar_delete.conf, chmod 600）
  python3 capture_trigger.py --restore 20261231_1510.jpg   ごみ箱から写真を戻す

※ ConoHa 上の /home/solar/capture_trigger.py（root 所有）の写し。
  変更して反映するには root でファイルを置き換え、systemctl restart solar-trigger が必要。
"""
import base64, hashlib, hmac, json, os, re, shutil, subprocess, sys, threading, time

TRIGGER = "/var/www/html/solar/trigger"
IMAGE_DIR = "/var/www/html/solar/images"
HOME = os.path.expanduser("~solar") if os.path.isdir(os.path.expanduser("~solar")) else os.path.expanduser("~")
TRASH = os.path.join(HOME, "trash")
PIN_CONF = os.path.join(HOME, ".solar_delete.conf")
LINE_CONF = os.path.join(HOME, ".solar_line.conf")
STATUS_PAGE = os.path.join(HOME, "status_page.py")
LINE_NOW = os.path.join(HOME, "line_now.py")
LINE_LOG = os.path.join(HOME, "line_now.log")
_line_slots = threading.BoundedSemaphore(3)          # 連打されても同時に動かすのは 3 つまで
TRASH_DAYS = 30
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
NAME_RE = re.compile(r"^\d{8}_\d{4}(_\d+)?\.jpg$")
MAX_FAIL, LOCK_SEC = 5, 15 * 60
_fail = {"count": 0, "until": 0.0}


def _hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def check_pin(pin, conf=None):
    try:
        with open(conf or PIN_CONF) as f:
            c = json.load(f)
    except (OSError, ValueError):
        return None                                  # 暗証番号が決まっていない
    return hmac.compare_digest(_hash(pin or "", c["salt"]), c["hash"])


def set_pin(conf=None):
    import getpass
    conf = conf or PIN_CONF
    a = getpass.getpass("削除の暗証番号（4 文字以上・画面には出ません）: ")
    if len(a) < 4 or a != getpass.getpass("もう一度: "):
        print("4 文字以上で、2 回同じものを入れてください。決めませんでした")
        return
    salt = os.urandom(16).hex()
    fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"salt": salt, "hash": _hash(a, salt)}, f)
    print(f"決めました: {conf}")


def clean_trash(now=None):
    now = now or time.time()
    if os.path.isdir(TRASH):
        for n in os.listdir(TRASH):
            p = os.path.join(TRASH, n)
            if os.path.isfile(p) and now - os.path.getmtime(p) > TRASH_DAYS * 86400:
                os.remove(p)


def pin_error(pin, now):
    """暗証番号が正しければ None、だめなら (HTTP の番号, 返事)。続けて間違えると LOCK_SEC 秒受け付けない。"""
    if now < _fail["until"]:
        return 429, {"status": "locked", "message": f"暗証番号を続けて間違えたため、{int((_fail['until'] - now) // 60) + 1} 分ほど待ってください"}
    ok = check_pin(pin if isinstance(pin, str) else "")
    if ok is None:
        return 503, {"status": "error", "message": "暗証番号が決まっていません（管理する人が設定します）"}
    if not ok:
        _fail["count"] += 1
        if _fail["count"] >= MAX_FAIL:
            _fail.update(count=0, until=now + LOCK_SEC)
        return 403, {"status": "error", "message": "暗証番号が違います"}
    _fail["count"] = 0
    return None


def ack_boot(t, pin, now=None):
    """(HTTP の番号, 返事) を返す。"""
    if not isinstance(t, str) or not TIME_RE.match(t):
        return 400, {"status": "error", "message": "時刻が正しくありません"}
    err = pin_error(pin, now or time.time())
    if err:
        return err
    try:
        r = subprocess.run([sys.executable, STATUS_PAGE, "--ack", t], capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        return 500, {"status": "error", "message": "時間がかかりすぎています。あとでもう一度試してください"}
    if r.returncode == 3:
        return 404, {"status": "error", "message": "その再起動の記録がありません（もう確認済みかもしれません）"}
    if r.returncode:
        print(r.stderr.decode(errors="replace")[-500:], file=sys.stderr)
        return 500, {"status": "error", "message": "確認済みにできませんでした"}
    return 200, {"status": "ok", "message": "確認済みにしました"}


def delete_photo(name, pin, now=None):
    """(HTTP の番号, 返事) を返す。"""
    now = now or time.time()
    if not isinstance(name, str) or not NAME_RE.match(name):
        return 400, {"status": "error", "message": "写真の名前が正しくありません"}
    err = pin_error(pin, now)
    if err:
        return err
    src = os.path.join(IMAGE_DIR, name)
    if not os.path.isfile(src):
        return 404, {"status": "error", "message": "その写真はもうありません"}
    os.makedirs(TRASH, exist_ok=True)
    dst = os.path.join(TRASH, name)
    shutil.move(src, dst)
    os.utime(dst, (now, now))                         # ごみ箱に入れた日から数える
    clean_trash(now)
    return 200, {"status": "ok", "message": f"削除しました（{TRASH_DAYS} 日間は元に戻せます）"}


def restore(name):
    src = os.path.join(TRASH, name)
    if not NAME_RE.match(name) or not os.path.isfile(src):
        print(f"ごみ箱にありません: {name}")
        return
    shutil.move(src, os.path.join(IMAGE_DIR, name))
    print(f"戻しました: {name}")


def line_events(body, signature, conf=None):
    """LINE からの本物の知らせなら「今すぐ通知」の replyToken の一覧、偽物・未設定なら None。"""
    try:
        with open(conf or LINE_CONF) as f:
            secret = json.load(f).get("secret")
    except (OSError, ValueError):
        secret = None
    if not secret:
        return None
    want = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest())
    if not hmac.compare_digest(want, (signature or "").encode()):
        return None
    try:
        events = json.loads(body).get("events") or []
    except ValueError:
        return []
    return [e["replyToken"] for e in events
            if e.get("type") == "postback" and e.get("postback", {}).get("data") == "now" and e.get("replyToken")
            and not e.get("deliveryContext", {}).get("isRedelivery")]


def line_reply(tokens):
    """line_now.py を裏で動かす（LINE にはすぐ 200 を返す必要がある）。"""
    if not _line_slots.acquire(blocking=False):
        return

    def work():
        try:
            with open(LINE_LOG, "a") as log:
                subprocess.run([sys.executable, LINE_NOW, "--reply"], stdout=log, stderr=log, timeout=90,
                               input=json.dumps({"tokens": tokens}).encode())
        except Exception as e:
            print(f"今すぐ通知に失敗: {type(e).__name__}: {e}", file=sys.stderr)
        finally:
            _line_slots.release()
    threading.Thread(target=work, daemon=True).start()


def make_app():
    from flask import Flask, jsonify, request
    app = Flask(__name__)

    @app.route('/capture', methods=['POST'])
    def capture():
        open(TRIGGER, 'w').close()
        return jsonify({"status": "ok"})

    @app.route('/capture_status', methods=['GET'])
    def status():
        return jsonify({"triggered": os.path.exists(TRIGGER)})

    @app.route('/capture/delete', methods=['POST'])
    def delete():
        d = request.get_json(silent=True) or {}
        code, body = delete_photo(d.get("file"), d.get("pin"))
        return jsonify(body), code

    @app.route('/capture/ack', methods=['POST'])
    def ack():
        d = request.get_json(silent=True) or {}
        code, body = ack_boot(d.get("t"), d.get("pin"))
        return jsonify(body), code

    @app.route('/capture/line', methods=['POST'])
    def line():
        if (request.content_length or 0) > 1_000_000:
            return jsonify({"status": "error"}), 413
        tokens = line_events(request.get_data(), request.headers.get("X-Line-Signature"))
        if tokens is None:
            return jsonify({"status": "error"}), 403
        if tokens:
            line_reply(tokens)
        return jsonify({"status": "ok"})

    return app


if __name__ == '__main__':
    if "--set-pin" in sys.argv:
        set_pin()
    elif "--restore" in sys.argv:
        restore(sys.argv[sys.argv.index("--restore") + 1])
    else:
        make_app().run(host='127.0.0.1', port=5001)
