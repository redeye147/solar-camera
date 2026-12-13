#!/usr/bin/env python3
"""RTSPカメラから1枚ずつ撮影し、リサイズ・圧縮してConoHaへ転送する（複数台対応）。

  capture.py        定時撮影: 今の時刻に撮る予定のカメラ（cameras.py の hours）を撮る
  capture.py --all  全部のカメラを撮る（「今すぐ撮影」から使う）

カメラが一時的に応答しない（Connection refused など）ことがあるため、
失敗時は CAPTURE_RETRY_WAIT 秒待って最大 CAPTURE_RETRIES 回まで撮り直す。
ファイル名の時刻は撮影開始時刻で固定する（:00 撮影が撮り直しで :01 になり
「手動」と誤表示されるのを防ぐ）。2 台目からはファイル名の末尾に「_2」などが付く。
定時撮影と「今すぐ撮影」が重なったときは、先の撮影が終わるまで待ってから撮る
（同時にカメラへつなぐと失敗しやすいため）。カメラも 1 台ずつ順番に撮る。
"""
import subprocess, datetime, fcntl, json, os, io, shutil, sys, time
from PIL import Image
import config
import cameras
import conoha_ssh

TMP_DIR   = "/tmp/solar"
TMP_RAW   = f"{TMP_DIR}/raw_{os.getpid()}.jpg"   # 撮影ごとに別のファイル
LOCK_FILE = f"{TMP_DIR}/capture.lock"
LOCK_WAIT = 300  # 秒。先の撮影（撮り直し込みで最大3分ほど）の終了を待つ上限
RETRY_DIR = getattr(config, "RETRY_DIR",
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "retry"))
MAX_BYTES = 62500
RESIZE_W  = 1280
RETRIES   = getattr(config, "CAPTURE_RETRIES", 3)
RETRY_WAIT = getattr(config, "CAPTURE_RETRY_WAIT", 15)  # 秒
PUBLISHED = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cameras_published.json")
# 終了コード: 0=全部の撮影・転送成功 / 1=全部の撮影失敗 / 2=撮影成功・一部転送失敗(retryへ退避)
#             3=一部のカメラだけ撮影失敗
CAMS = cameras.load()


def log(msg):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def mask(text):
    for c in CAMS:
        if c["password"]:
            text = text.replace(c["password"], "****")
    return text


def grab_frame(url):
    """1フレーム取得。成功で None、失敗でエラー文字列を返す。"""
    if os.path.exists(TMP_RAW):
        os.remove(TMP_RAW)  # 前回の残骸で成功と誤判定しないように
    try:
        r = subprocess.run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-timeout", "10000000",          # RTSP接続のタイムアウト(マイクロ秒)
            "-i", url,
            "-frames:v", "1",
            "-q:v", "2",
            "-update", "1",
            TMP_RAW,
        ], capture_output=True, timeout=40)
    except subprocess.TimeoutExpired:
        return "ffmpeg タイムアウト(40秒)"
    if os.path.exists(TMP_RAW) and os.path.getsize(TMP_RAW) > 0:
        return None
    if os.path.exists(TMP_RAW):
        os.remove(TMP_RAW)
    return mask(r.stderr.decode(errors="replace").strip()) or f"ffmpeg 終了コード {r.returncode}"


def shoot(cam, timestamp):
    """1 台を撮って転送する。0=成功 / 1=撮影失敗 / 2=撮影成功・転送失敗。"""
    tag = f"[{cam['name']}] " if len(CAMS) > 1 else ""
    for attempt in range(1, RETRIES + 1):
        err = grab_frame(cam["url"])
        if err is None:
            break
        log(f"{tag}撮影失敗 ({attempt}/{RETRIES}回目): {err}")
        if attempt < RETRIES:
            time.sleep(RETRY_WAIT)
    else:
        log(f"{tag}撮影失敗: リトライ上限に達しました")
        return 1

    img = Image.open(TMP_RAW)
    img = img.resize((RESIZE_W, int(img.height * RESIZE_W / img.width)))
    quality = 70
    while quality >= 10:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        if buf.tell() <= MAX_BYTES:
            break
        quality -= 5

    out_path = f"{TMP_DIR}/{timestamp}{cam['suffix']}.jpg"
    with open(out_path, "wb") as f:
        f.write(buf.getvalue())
    os.remove(TMP_RAW)
    log(f"{tag}✅ 撮影完了: {out_path} ({buf.tell() / 1024:.1f}KB / quality={quality})")

    result = conoha_ssh.scp_to(out_path, f"{config.CONOHA_IMG_DIR}/")  # 接続を使い回す
    if conoha_ssh.ok(result):
        log(f"{tag}✅ ConoHa転送成功")
        os.remove(out_path)
        return 0
    log(f"{tag}❌ 転送失敗 → retryへ退避: {conoha_ssh.err(result)}")
    shutil.move(out_path, os.path.join(RETRY_DIR, os.path.basename(out_path)))
    return 2   # poll.py が再送する


def publish_list():
    """カメラの名前と撮る時刻を ConoHa の cameras.json に置く（変わったときだけ）。"""
    text = json.dumps(cameras.public(CAMS), ensure_ascii=False)
    try:
        with open(PUBLISHED, encoding="utf-8") as f:
            if f.read() == text:
                return
    except OSError:
        pass
    r = conoha_ssh.ssh(f"cat > {config.CONOHA_REMOTE_BASE}/cameras.json", data=text, timeout=30)
    if conoha_ssh.ok(r):
        with open(PUBLISHED, "w", encoding="utf-8") as f:
            f.write(text)
        log("カメラの一覧を ConoHa に置きました")


os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(RETRY_DIR, exist_ok=True)

now = datetime.datetime.now()
timestamp = now.strftime("%Y%m%d_%H%M")  # 撮影開始時刻で固定（全カメラ共通）
targets = CAMS if "--all" in sys.argv else [c for c in CAMS if now.hour in c["hours"]]
if not targets:
    targets = CAMS   # 予定外の時刻に手で実行したときは全部撮る

lock = open(LOCK_FILE, "w")
for waited in range(LOCK_WAIT + 1):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if waited == 0:
            log("別の撮影が実行中のため、終わるまで待ちます")
        time.sleep(1)
else:
    log(f"撮影失敗: 別の撮影が {LOCK_WAIT} 秒たっても終わりません")
    sys.exit(1)
names = "・".join(c["name"] for c in targets) if len(CAMS) > 1 else ""
log(f"撮影開始 ({timestamp}){' ' + names if names else ''}")

codes = [shoot(c, timestamp) for c in targets]
try:
    publish_list()
except Exception as e:   # 一覧が置けなくても撮影には影響させない（次回また試す）
    log(f"カメラの一覧を置けませんでした: {e}")

if all(c == 1 for c in codes):
    sys.exit(1)
if any(c == 1 for c in codes):
    sys.exit(3)
sys.exit(2 if 2 in codes else 0)
