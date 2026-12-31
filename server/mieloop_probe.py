#!/usr/bin/env python3
"""みえるーぷから 1 時間ごとのデータが取れるかを調べる（調査用・一度きり。何も書き換えない）。

ConoHa の solar で実行する（Pi からなら）:
  ssh -i ~/.ssh/id_rsa solar@118.27.6.39 'python3 -' < ~/solar/server/mieloop_probe.py

ID・パスワード・_token などの値は表示しない。表示するのは、画面にある選択肢の名前と、
CSV の先頭の数行（発電量の数字）だけ。
"""
import os, re, sys
from datetime import date
sys.path.insert(0, os.path.expanduser("~"))
from mieloop import Mieloop, BASE, PLANT_ID

SECRET = re.compile(r"token|password|login|csrf|session|key", re.I)

m = Mieloop()
today = date.today()

print("== 1. 発電量の画面にある「表示の単位」の選択肢")
for t in ("day", "hour", "time", "month"):
    try:
        h = m._get(f"{BASE}/plant/index/{PLANT_ID}?type={t}")
    except Exception as e:
        print(f"  type={t}: 開けず {type(e).__name__}")
        continue
    types = sorted(set(re.findall(r'[?&]type=([a-z_]+)', h)))
    radios = sorted(set(re.findall(r'name="type"[^>]*value="([^"]+)"', h) + re.findall(r'value="([^"]+)"[^>]*name="type"', h)))
    print(f"  type={t}: 長さ {len(h)}・リンクの type {types}・選択肢の type {radios}")

print("== 2. グラフのデータの出どころ（URL らしきもの）")
h = m._get(f"{BASE}/plant/index/{PLANT_ID}?type=day")
urls = sorted(set(u for u in re.findall(r'''["'](/[a-z_/]+(?:graph|chart|ajax|api|json|data|power)[a-z_/]*)[^"']*["']''', h, re.I)))
print("  ", urls[:30])
for var in re.findall(r'(?:var|let|const)\s+(\w*(?:data|graph|chart|power|hour)\w*)\s*=', h, re.I)[:20]:
    print("  JS の変数:", var)
nums = re.findall(r'\[(?:\s*-?\d+(?:\.\d+)?\s*,){23}\s*-?\d+(?:\.\d+)?\s*\]', h)
print(f"  24 個の数字の並び: {len(nums)} 個" + (f"（例 {nums[0][:120]}）" if nums else ""))

print("== 3. CSV のフォームの欄の名前（値は伏せる）")
f = m._csv_form()
for k, v in f.items():
    print(f"  {k} = {'***' if SECRET.search(k) else v}")

print("== 4. CSV を「1 時間ごと」で取ってみる（今日の分）")
for t in ("hour", "time", "hourly", "day_hour"):
    g = dict(f)
    g.update({"type": t, "pcs_id": "",
              "date[year]": today.year, "date[month]": f"{today.month:02d}", "date[day]": f"{today.day:02d}",
              "start_date[year]": today.year, "start_date[month]": f"{today.month:02d}", "start_date[day]": f"{today.day:02d}",
              "end_date[year]": today.year, "end_date[month]": f"{today.month:02d}", "end_date[day]": f"{today.day:02d}"})
    try:
        raw = m._open(f"{BASE}/plant/csv_download", g).read()
    except Exception as e:
        print(f"  type={t}: 失敗 {type(e).__name__}")
        continue
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932", "replace")
    lines = [l for l in text.splitlines() if l.strip()]
    looks_html = text.lstrip().startswith("<")
    print(f"  type={t}: {len(lines)} 行{'（HTML のページ＝CSV ではない）' if looks_html else ''}")
    if not looks_html:
        for l in lines[:12]:
            print("    " + l[:120])
