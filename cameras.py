"""カメラの一覧（Pi 側）。

config.py に CAMERAS が無ければ、今までどおり CAMERA_HOST などの 1 台だけを使う。
2 台目からは config.py の CAMERAS に 1 行足す:

    CAMERAS = [
        {"name": "全体", "host": "192.168.1.10"},
        {"name": "西側", "host": "192.168.1.11", "hours": [10, 13, 15]},
    ]

  name  : 写真のページ・日報に出す名前
  host  : カメラの IP アドレス（ルーターで固定しておく）
  hours : 撮る時刻（省略すると 1 台目と同じ 4〜20 時の毎時）。手動の「今すぐ撮影」は全台
  user / password / port / path : 省略すると CAMERA_USER などの値を使う

写真のファイル名は 1 台目が今までどおり「20261213_1200.jpg」、
2 台目からは「20261213_1200_2.jpg」のように番号が付く。
"""
import config

ALL_HOURS = list(range(4, 21))   # 定時撮影（crontab の 0 4-20 * * *）


def load():
    raw = getattr(config, "CAMERAS", None) or [{"name": "カメラ"}]
    cams = []
    for i, c in enumerate(raw, start=1):
        user = c.get("user", getattr(config, "CAMERA_USER", "admin"))
        pw = c.get("password", getattr(config, "CAMERA_PASS", ""))
        host = c.get("host") or getattr(config, "CAMERA_HOST", "")
        port = c.get("port", getattr(config, "CAMERA_PORT", 554))
        path = c.get("path", getattr(config, "CAMERA_PATH", "h264Preview_01_sub"))
        if i == 1 and "host" not in c and hasattr(config, "RTSP_URL"):
            url = config.RTSP_URL          # 今までの 1 台だけの設定
        else:
            url = f"rtsp://{user}:{pw}@{host}:{port}/{path}"
        cams.append({"id": i, "name": c.get("name") or f"カメラ{i}", "host": host,
                     "port": port, "password": pw, "url": url,
                     "hours": sorted(c.get("hours") or ALL_HOURS),
                     "suffix": "" if i == 1 else f"_{i}"})
    return cams


def public(cams):
    """ConoHa に置く一覧（名前と撮る時刻だけ。アドレスやパスワードは載せない）。"""
    return [{"id": c["id"], "name": c["name"], "hours": c["hours"], "suffix": c["suffix"]}
            for c in cams]


def primary_host():
    return load()[0]["host"]


if __name__ == "__main__":   # 確認用: python3 cameras.py
    for c in load():
        print(f"{c['id']}: {c['name']} {c['host']}:{c['port']} 撮影 {c['hours'][0]}〜{c['hours'][-1]}時"
              f"（{len(c['hours'])}回） ファイル名 YYYYMMDD_HHMM{c['suffix']}.jpg")
