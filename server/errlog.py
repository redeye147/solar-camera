#!/usr/bin/env python3
"""エラー履歴（errors.html 用）。ConoHa で使う。

直近 KEEP 件を /var/www/html/solar/errors.json に書く。集めるもの:
  - Pi から届く異常ログ（network_alert.txt と、20:05 のメール後の ~/archive/network_alert.log）
    回線断・SIM 切替・再起動・自動更新の問題。「自動更新しました」（成功のお知らせ）は載せない
  - ConoHa で起きたこと（~/archive/events.jsonl に record() で残す）
    撮影停止・撮影再開（check_rpi.py）、PCS の警報・停止・再開（pcs_watch.py）、撮影の欠け（日報）

サイトにはパスワードが無いので、IP アドレス・回線の名前（eth0/wwan0 など）・経路の数値は消して載せる。

  errlog.py          errors.json を作り直す（check_rpi.py が毎時呼ぶ）
  errlog.py --print  作らずに一覧を表示する
"""
import json, os, re, sys
from datetime import datetime

WEB = "/var/www/html/solar"
OUT = os.path.join(WEB, "errors.json")
ALERT_FILE = os.path.join(WEB, "network_alert.txt")
ALERT_ARCHIVE = os.path.expanduser("~/archive/network_alert.log")
EVENTS = os.path.expanduser("~/archive/events.jsonl")
KEEP = 30
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2})(?::\d{2})?\s+(.*)$")


def clean(text):
    """公開ページに載せない情報を消す。"""
    t = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d+)?\b", "(IP)", text)
    t = re.sub(r"[\(（]\s*(?:eth0|wwan0|ppp0)[^)）]*[\)）]", "", t)          # (eth0 metric 900)
    t = re.sub(r"経路:\s*[\w-]+,?\s*", "", t)                                 # 経路: wwan0,
    t = re.sub(r"\b(?:eth0|wwan0|ppp0|cdc-wdm0)\b", "回線", t)
    t = re.sub(r"[\(（]\s*[\)）]", "", t)                                       # 空になったかっこ
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t[:120]


def kind_of(text):
    for key, kind in (("箱の", "温度"), ("CPU", "温度"), ("自動更新", "自動更新"), ("再起動", "再起動"), ("SIM", "SIM"),
                      ("撮影", "撮影"), ("カメラ", "撮影"), ("PCS", "PCS")):
        if key in text:
            return kind
    return "回線"


def network_items():
    items = []
    for path in (ALERT_ARCHIVE, ALERT_FILE):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = TS_RE.match(line.strip())
                    if not m or "自動更新しました" in m.group(2):
                        continue
                    x = m.group(2)
                    ok = ("復旧" in x and not any(w in x for w in ("失敗", "しません", "試みます"))) \
                        or "LAN優先に戻しました" in x
                    items.append({"t": m.group(1), "kind": kind_of(x), "text": x, "ok": ok})
        except OSError:
            pass
    return items


def event_items():
    items = []
    try:
        with open(EVENTS, encoding="utf-8") as f:
            for line in f:
                try:
                    items.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return items


def collect():
    seen, out = set(), []
    for it in network_items() + event_items():
        it = {"t": it["t"], "kind": it.get("kind") or kind_of(it["text"]),
              "text": clean(it["text"]), "ok": bool(it.get("ok")), **({"ack": True} if it.get("ack") else {})}
        key = (it["t"], it["text"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    out.sort(key=lambda i: i["t"], reverse=True)
    return out[:KEEP]


def write(path=None):
    path = path or OUT
    data = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "items": collect()}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)
    return data


def ack(kind, times, text):
    """record() で残した行（kind と時刻が一致）を、確認済み（ok 扱い）に書きかえる。"""
    items = event_items()
    for e in items:
        if e.get("kind") == kind and e.get("t") in times:
            e.update(text=text, ok=True, ack=True)
    with open(EVENTS + ".tmp", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in items)
    os.replace(EVENTS + ".tmp", EVENTS)
    write()


def record(kind, text, ok=False, when=None, once_per_day=False):
    """ConoHa で起きたことを残す（ok=True は復旧）。ページも作り直す。失敗しても通知は止めない。
    once_per_day=True なら、同じ日に同じ内容がすでにあれば残さない（日報を手で動かしたとき用）。"""
    try:
        os.makedirs(os.path.dirname(EVENTS), exist_ok=True)
        t = (when or datetime.now()).strftime("%Y-%m-%d %H:%M")
        if once_per_day and any(e.get("t", "")[:10] == t[:10] and e.get("text") == text
                                for e in event_items()):
            return
        with open(EVENTS, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": t, "kind": kind, "text": text, "ok": ok}, ensure_ascii=False) + "\n")
        write()
    except Exception as e:
        print(f"エラー履歴に書けません: {type(e).__name__}: {e}")


if __name__ == "__main__":
    if "--print" in sys.argv:
        for i in collect():
            print(f"{i['t']} [{i['kind']}]{' ✅' if i['ok'] else ''} {i['text']}")
    else:
        d = write()
        print(f"エラー履歴: {OUT}（{len(d['items'])} 件）")
