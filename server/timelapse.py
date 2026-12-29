#!/usr/bin/env python3
"""定点撮影の写真を GIF（タイムラプス）にする（ConoHa の cron: 「25 20 * * *」）。

  1 日: その日の 4〜20 時の毎時の写真 → timelapse/YYYYMMDD.gif（直近 KEEP_DAYS 日分を残す）
  1 か月: その月の毎日 PHOTO_HOUR 時（前後 1 時間まで）の写真 → timelapse/YYYYMM.gif（ずっと残す）
          毎日作り直すので月の途中は途中まで。月末の 20:25 にその月の分がそろい、翌月 1 日の月報で使う
  カメラが 2 台以上なら、2 台目からはファイル名の後ろに _2 などが付く。
  一覧は timelapse/index.json（timelapse.html が読む）。

  timelapse.py                      今日の 1 日分と、今月の 1 か月分を作る（cron 用）
  timelapse.py --date 2026-12-29    その日の 1 日分
  timelapse.py --month 2026-11      その月の 1 か月分
Pillow（python3-pil）が要る。無ければ何もしない（root で apt install python3-pil）。
"""
import calendar, json, os, re, sys
from datetime import date, datetime, timedelta
import camlist

WEB = "/var/www/html/solar"
IMAGE_DIR = f"{WEB}/images"
OUT_DIR = f"{WEB}/timelapse"
PHOTO_HOUR = 15          # 1 か月分に使う時刻（日報の写真と同じ。影の変化が見やすい）
WIDTH = 480              # GIF の幅（スマホで見る大きさ。1 日分で 1〜2MB）
DAY_MS, MONTH_MS, LAST_MS = 600, 450, 1500   # 1 枚の表示時間。最後の 1 枚は長めに止める
KEEP_DAYS = 90
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"]


def _font(size):
    from PIL import ImageFont
    for p in FONTS:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def frame(path, label):
    """縮小して、左下に日時を入れる（GIF 用の 256 色に変換）。"""
    from PIL import Image, ImageDraw
    im = Image.open(path).convert("RGB")
    h = round(im.height * WIDTH / im.width)
    im = im.resize((WIDTH, h), Image.LANCZOS)
    d = ImageDraw.Draw(im)
    f = _font(max(14, WIDTH // 26))
    x0, y0, x1, y1 = d.textbbox((0, 0), label, font=f)
    pad = 5
    d.rectangle((0, h - (y1 - y0) - pad * 2 - 2, x1 - x0 + pad * 2, h), fill=(0, 0, 0))
    d.text((pad - x0, h - (y1 - y0) - pad - 2 - y0), label, font=f, fill=(255, 255, 255))
    return im.quantize(colors=256, method=Image.MEDIANCUT, dither=Image.NONE)


def save_gif(frames, out, ms):
    if not frames:
        return None
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    durations = [ms] * (len(frames) - 1) + [LAST_MS]
    frames[0].save(tmp, format="GIF", save_all=True, append_images=frames[1:],
                   duration=durations, loop=0, optimize=True)
    os.replace(tmp, out)
    return out


def daily(day, cam, image_dir=IMAGE_DIR, out_dir=OUT_DIR):
    """その日の毎時（:00）の写真を時刻順に並べた GIF。写真が 2 枚未満なら作らない。"""
    names = sorted(n for n in camlist.files(cam, day, image_dir) if n[11:13] == "00")
    if len(names) < 2:
        return None
    frames = [frame(os.path.join(image_dir, n), f"{day.month}/{day.day} {n[9:11]}:00") for n in names]
    return save_gif(frames, os.path.join(out_dir, f"{day:%Y%m%d}{cam['suffix']}.gif"), DAY_MS)


def pick(names, hour):
    """hour 時にいちばん近い毎時の写真（前後 1 時間まで）。"""
    near = [n for n in names if n[11:13] == "00" and abs(int(n[9:11]) - hour) <= 1]
    return min(near, key=lambda n: (abs(int(n[9:11]) - hour), n)) if near else None


def monthly(y, m, cam, image_dir=IMAGE_DIR, out_dir=OUT_DIR, upto=None):
    """その月の毎日 PHOTO_HOUR 時の写真を日付順に並べた GIF（upto の日まで）。"""
    last = calendar.monthrange(y, m)[1]
    if upto and (upto.year, upto.month) == (y, m):
        last = upto.day
    frames = []
    for dd in range(1, last + 1):
        day = date(y, m, dd)
        n = pick(camlist.files(cam, day, image_dir), PHOTO_HOUR)
        if n:
            frames.append(frame(os.path.join(image_dir, n), f"{m}/{dd} {n[9:11]}:00"))
    if len(frames) < 2:
        return None
    return save_gif(frames, os.path.join(out_dir, f"{y}{m:02d}{cam['suffix']}.gif"), MONTH_MS)


def cleanup(today, out_dir=OUT_DIR):
    """KEEP_DAYS より古い 1 日分の GIF を消す（1 か月分は残す）。"""
    limit = f"{today - timedelta(days=KEEP_DAYS):%Y%m%d}"
    for n in os.listdir(out_dir) if os.path.isdir(out_dir) else []:
        mt = re.match(r"^(\d{8})(_\d+)?\.gif$", n)
        if mt and mt.group(1) < limit:
            os.remove(os.path.join(out_dir, n))


def write_index(out_dir=OUT_DIR):
    """timelapse.html 用の一覧: {"days": [...], "months": [...]}（新しい順）。"""
    names = sorted(os.listdir(out_dir), reverse=True) if os.path.isdir(out_dir) else []
    data = {"days": [n for n in names if re.match(r"^\d{8}(_\d+)?\.gif$", n)],
            "months": [n for n in names if re.match(r"^\d{6}(_\d+)?\.gif$", n)],
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M")}
    tmp = os.path.join(out_dir, "index.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(out_dir, "index.json"))


def month_url(y, m, site="https://solar.redeye-lab.com"):
    """月報に載せるリンク（1 台目の 1 か月分。無ければ作ってみる。作れなければ None）。"""
    cam = camlist.load()[0]
    path = os.path.join(OUT_DIR, f"{y}{m:02d}{cam['suffix']}.gif")
    if not os.path.exists(path):
        try:
            if monthly(y, m, cam):
                write_index()
        except Exception:
            return None
    return f"{site}/timelapse/{y}{m:02d}{cam['suffix']}.gif" if os.path.exists(path) else None


def main():
    try:
        import PIL  # noqa: F401
    except ImportError:
        print("Pillow がありません。root で: apt install -y python3-pil")
        return
    args = sys.argv[1:]
    cams = camlist.load()
    today = date.today()
    made = []
    if "--month" in args:
        y, m = map(int, args[args.index("--month") + 1].split("-"))
        made += [monthly(y, m, c) for c in cams]
    else:
        day = date.fromisoformat(args[args.index("--date") + 1]) if "--date" in args else today
        made += [daily(day, c) for c in cams]
        if "--date" not in args:
            made += [monthly(today.year, today.month, c, upto=today) for c in cams]
            cleanup(today)
    write_index()
    for p in made:
        if p:
            print(f"作成: {p}（{os.path.getsize(p) // 1024}KB）")
    if not any(made):
        print("写真が足りないため、作りませんでした（2 枚以上必要）")


if __name__ == "__main__":
    main()
