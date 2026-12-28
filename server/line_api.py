#!/usr/bin/env python3
"""ConoHa から LINE（Messaging API）へ直接送る。

GAS（Gmail → LINE の転送）とは別に、監視システムの通知だけを ConoHa から送るためのもの。
設定ファイル ~/.solar_line.conf（JSON, chmod 600）があるときだけ使う。無ければ各スクリプトは
今までどおりメールで送る（GAS が LINE へ転送する）。

  {"token": "チャネルアクセストークン（長期）", "to": []}
    to が空なら公式アカウントの友だち全員へ（broadcast）。
    ユーザー ID（U で始まる 33 文字）を並べれば、その人たちだけへ送る。

  line_api.py --setup   トークンを入力して設定ファイルを作る（画面に表示しない）
  line_api.py --test    テストメッセージを送る
  line_api.py --richmenu  トーク画面の下のメニュー（richmenu.png の 4 つのボタン）を作り直す
"""
import json, os, sys, urllib.error, urllib.request

CONF = os.environ.get("SOLAR_LINE_CONF", os.path.expanduser("~/.solar_line.conf"))
API = "https://api.line.me/v2/bot/message/"
BOT = "https://api.line.me/v2/bot/"
SITE = "https://solar.redeye-lab.com"
MENU_IMAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "richmenu.png")
# メニューのボタン（2 段 × 3 列。上の段の左から。画像 2500x1686 を 6 等分。None は空き）
MENU = [("今の状態", f"{SITE}/status.html"), ("カメラ", f"{SITE}/"), ("発電量グラフ", f"{SITE}/power.html"),
        ("エラー", f"{SITE}/errors.html"), ("今日の詳細", f"{SITE}/report.html"), None]
MENU_COLS, MENU_W, MENU_H = 3, 2500, 1686
MAX_TEXT = 4900                     # LINE の1吹き出しは 5000 文字まで


def _conf():
    try:
        with open(CONF) as f:
            c = json.load(f)
        return c if c.get("token") else None
    except (OSError, ValueError):
        return None


def configured():
    """ConoHa から直接 LINE に送る設定があるか。"""
    return _conf() is not None


def send(text):
    """LINE へ文章を1通送る。送れたら True。失敗時は理由を表示して False。"""
    return send_messages([{"type": "text", "text": text[:MAX_TEXT]}])


def send_messages(msgs):
    """LINE へメッセージ（文章・Flex など、5 つまで）を送る。送れたら True。"""
    c = _conf()
    if not c:
        print(f"LINE の設定がありません（{CONF}）")
        return False
    to = [u for u in c.get("to") or [] if u]
    msgs = msgs[:5]
    if not to:
        path, payload = "broadcast", {"messages": msgs}
    elif len(to) == 1:
        path, payload = "push", {"to": to[0], "messages": msgs}
    else:
        path, payload = "multicast", {"to": to, "messages": msgs}
    req = urllib.request.Request(API + path, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + c["token"],
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30):
            return True
    except urllib.error.HTTPError as e:
        print(f"LINE 送信失敗: {e.code} {e.read().decode(errors='replace')[:300]}")
    except Exception as e:
        print(f"LINE 送信失敗: {type(e).__name__}: {e}")
    return False


def notify(subject, body, fallback_mail=True, line=None):
    """監視システムの通知: 設定があれば LINE へ直接、無ければメール（GAS が LINE へ転送）。
    line を渡すと、LINE にはその短い文だけを送る（詳しくはメールとエラーページ）。"""
    if configured():
        return send(line or f"{subject}\n{body}")
    if fallback_mail:
        import mailer
        return mailer.send(subject, body)
    return False


def _call(method, url, token, data=None, ctype="application/json"):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
    return json.loads(body) if body.strip() else {}


def richmenu():
    """メニューを作って全員の既定にする。前に作ったメニューは消す。"""
    c = _conf()
    if not c:
        print(f"LINE の設定がありません（{CONF}）")
        return False
    t = c["token"]
    rows = (len(MENU) + MENU_COLS - 1) // MENU_COLS
    w, h = MENU_W // MENU_COLS, MENU_H // rows
    menu = {"size": {"width": MENU_W, "height": MENU_H}, "selected": True,
            "name": "solar-menu", "chatBarText": "メニュー",
            "areas": [{"bounds": {"x": (i % MENU_COLS) * w, "y": (i // MENU_COLS) * h, "width": w, "height": h},
                       "action": {"type": "uri", "label": b[0], "uri": b[1]}}
                      for i, b in enumerate(MENU) if b]}
    try:
        old = [m["richMenuId"] for m in _call("GET", BOT + "richmenu/list", t).get("richmenus", [])]
        mid = _call("POST", BOT + "richmenu", t, json.dumps(menu).encode())["richMenuId"]
        with open(MENU_IMAGE, "rb") as f:
            _call("POST", f"https://api-data.line.me/v2/bot/richmenu/{mid}/content", t, f.read(), "image/png")
        _call("POST", BOT + f"user/all/richmenu/{mid}", t)
        for o in old:
            _call("DELETE", BOT + f"richmenu/{o}", t)
    except urllib.error.HTTPError as e:
        print(f"メニューの設定に失敗: {e.code} {e.read().decode(errors='replace')[:300]}")
        return False
    except Exception as e:
        print(f"メニューの設定に失敗: {type(e).__name__}: {e}")
        return False
    print(f"メニューを設定しました（{' / '.join(b[0] for b in MENU if b)}）。"
          "LINE のトーク画面を開き直すと下に出ます")
    return True


def setup():
    import getpass
    token = getpass.getpass("チャネルアクセストークン（長期）を貼り付けて Enter（表示されません）: ").strip()
    if len(token) < 100:
        print("短すぎます。LINE Developers の「Messaging API設定」の長期トークンを貼ってください")
        sys.exit(1)
    fd = os.open(CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"token": token, "to": []}, f)
    os.chmod(CONF, 0o600)
    print(f"保存しました: {CONF}（友だち全員へ送る設定）。次に: python3 line_api.py --test")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup()
    elif "--richmenu" in sys.argv:
        sys.exit(0 if richmenu() else 1)
    elif "--test" in sys.argv:
        ok = send("[テスト] 太陽光発電所の監視システムから LINE への送信テストです")
        print("送信成功" if ok else "送信失敗")
        sys.exit(0 if ok else 1)
    else:
        print(__doc__)
