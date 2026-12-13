"""カメラの一覧（ConoHa 側）。

Pi の capture.py が /var/www/html/solar/cameras.json に、名前と撮る時刻だけを置く。
無ければ今までどおりカメラ 1 台（4〜20 時の毎時）として扱う。
写真のファイル名は 1 台目が「20261213_1200.jpg」、2 台目からは「20261213_1200_2.jpg」。
"""
import glob, json, os, re

WEB = "/var/www/html/solar"
IMAGE_DIR = f"{WEB}/images"
LIST = f"{WEB}/cameras.json"
DEFAULT = [{"id": 1, "name": "カメラ", "hours": list(range(4, 21)), "suffix": ""}]


def load(path=LIST):
    try:
        with open(path, encoding="utf-8") as f:
            cams = json.load(f)
        if isinstance(cams, list) and cams and all("id" in c for c in cams):
            for c in cams:
                c.setdefault("suffix", "" if c["id"] == 1 else f"_{c['id']}")
                c.setdefault("hours", DEFAULT[0]["hours"])
                c.setdefault("name", f"カメラ{c['id']}")
            return cams
    except (OSError, ValueError):
        pass
    return [dict(c) for c in DEFAULT]


def name_re(cam):
    """そのカメラの写真のファイル名に合う正規表現（グループ 1 が YYYYMMDD_HHMM）。"""
    return re.compile(r"^(\d{8}_\d{4})" + re.escape(cam["suffix"]) + r"\.jpg$")


def files(cam, day=None, image_dir=IMAGE_DIR):
    """そのカメラの写真のファイル名（並び替え済み）。day を渡すとその日だけ。"""
    pat = f"{day:%Y%m%d}_*.jpg" if day else "*.jpg"
    rx = name_re(cam)
    return sorted(n for n in (os.path.basename(p) for p in glob.glob(f"{image_dir}/{pat}"))
                  if rx.match(n))
