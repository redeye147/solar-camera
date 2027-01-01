#!/usr/bin/env python3
"""箱の中の温度・湿度を測って ConoHa へ送る（Pi の cron: */5 * * * *）。

  - Pi の CPU 温度はいつも測る（センサー無しでも、夏の熱のこもり方がわかる）
  - I2C の温湿度センサーがつながっていれば、箱の温度・湿度も測る
    SHT31 / SHT35（0x44・0x45）、SHT40 / SHT41 / SHT45（0x44）、BME280（0x76・0x77）に対応。
    つなぐだけで自動で見つける（追加のライブラリは不要）
  - 測った値は box_env_pending.csv に貯め、ConoHa の ~/archive/box_env.csv へ追記する。
    回線断のあいだは貯めておき、つながったら まとめて送る
  - 通知の判断は ConoHa 側（check_rpi.py が毎時）で行う

1 行の形: 日時,CPU温度,箱の温度,箱の湿度,センサー名（センサーが無ければ空欄）

使い方:
  python3 box_env.py            測って送る（通常は cron から）
  python3 box_env.py --print    測った値を表示するだけ（送らない）
  python3 box_env.py --install  crontab に登録（何度実行しても1行だけ）
  python3 box_env.py --status   「今の状態」ページに送る Pi の状態を表示するだけ（送らない）

あわせて、Pi の状態（起動時刻・回線・SIM の電波・今月の通信量・再送待ち・SD カード・メモリ・負荷）を
ConoHa の ~/archive/pi_status.json に送る（「今の状態」ページ用。回線の名前や IP は送らない）。

センサーの配線（Pi のピン番号）: 3.3V=1番、SDA=3番、SCL=5番、GND=6番（または9番）
I2C を有効にする: sudo raspi-config nonint do_i2c 0 （そのあと再起動）
"""
import fcntl, glob, json, os, re, struct, subprocess, sys, time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
PENDING = os.path.join(BASE, "box_env_pending.csv")
LOCK = os.path.join(BASE, ".box_env.lock")
I2C_DEV = "/dev/i2c-1"
I2C_SLAVE = 0x0703
REMOTE_FILE = "~/archive/box_env.csv"
MAX_PENDING = 3000            # 回線断が長引いても約10日分まで（古い方から捨てる）
CRON_LINE = f"*/5 * * * * /usr/bin/python3 {BASE}/box_env.py >> {BASE}/box_env.log 2>&1"


def cpu_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000
    except (OSError, ValueError):
        return None


# ---------------- I2C（ライブラリを使わず /dev/i2c-1 を直接読む） ----------------
class I2C:
    def __init__(self, addr):
        self.fd = os.open(I2C_DEV, os.O_RDWR)
        fcntl.ioctl(self.fd, I2C_SLAVE, addr)

    def write(self, *data):
        os.write(self.fd, bytes(data))

    def read(self, n):
        return os.read(self.fd, n)

    def reg(self, r, n):
        self.write(r)
        return self.read(n)

    def close(self):
        os.close(self.fd)


def crc8(data):
    """Sensirion（SHT）の CRC。読み取りの化けを見分ける。"""
    c = 0xFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x31) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def sht_words(raw):
    if len(raw) != 6 or crc8(raw[0:2]) != raw[2] or crc8(raw[3:5]) != raw[5]:
        raise ValueError("CRC")
    return (raw[0] << 8) | raw[1], (raw[3] << 8) | raw[4]


def read_sht3x(addr):
    d = I2C(addr)
    try:
        d.write(0x24, 0x00)            # 1 回測定・高精度
        time.sleep(0.02)
        t, h = sht_words(d.read(6))
    finally:
        d.close()
    return -45 + 175 * t / 65535, 100 * h / 65535


def read_sht4x(addr):
    d = I2C(addr)
    try:
        d.write(0xFD)                  # 1 回測定・高精度
        time.sleep(0.015)
        t, h = sht_words(d.read(6))
    finally:
        d.close()
    return -45 + 175 * t / 65535, min(100, max(0, -6 + 125 * h / 65535))


def read_bme280(addr):
    d = I2C(addr)
    try:
        chip = d.reg(0xD0, 1)[0]
        if chip not in (0x60, 0x58):   # 0x60=BME280、0x58=BMP280（湿度なし）
            raise ValueError("not BME280")
        c1 = d.reg(0x88, 24)
        T1, T2, T3 = struct.unpack("<Hhh", c1[0:6])
        hum = chip == 0x60
        if hum:
            H1 = d.reg(0xA1, 1)[0]
            c2 = d.reg(0xE1, 7)
            H2 = struct.unpack("<h", c2[0:2])[0]
            H3 = c2[2]
            H4 = (struct.unpack("b", c2[3:4])[0] << 4) | (c2[4] & 0x0F)
            H5 = (struct.unpack("b", c2[5:6])[0] << 4) | (c2[4] >> 4)
            H6 = struct.unpack("b", c2[6:7])[0]
            d.write(0xF2, 0x01)        # 湿度 x1
        d.write(0xF4, 0x25)            # 温度 x1・気圧 x1・1 回測定
        time.sleep(0.05)
        raw = d.reg(0xF7, 8)
    finally:
        d.close()
    adc_t = (raw[3] << 12) | (raw[4] << 4) | (raw[5] >> 4)
    v1 = (adc_t / 16384 - T1 / 1024) * T2
    v2 = ((adc_t / 131072 - T1 / 8192) ** 2) * T3
    t_fine = v1 + v2
    temp = t_fine / 5120
    if not hum:
        return temp, None
    adc_h = (raw[6] << 8) | raw[7]
    h = t_fine - 76800
    h = (adc_h - (H4 * 64 + H5 / 16384 * h)) * (
        H2 / 65536 * (1 + H6 / 67108864 * h * (1 + H3 / 67108864 * h)))
    h = h * (1 - H1 * h / 524288)
    return temp, min(100, max(0, h))


SENSORS = [("SHT3x", read_sht3x, 0x44), ("SHT3x", read_sht3x, 0x45),
           ("SHT4x", read_sht4x, 0x44), ("BME280", read_bme280, 0x76),
           ("BME280", read_bme280, 0x77)]


def read_sensor():
    """つながっているセンサーを探して (温度, 湿度, 名前) を返す。無ければ None。"""
    if not os.path.exists(I2C_DEV):
        return None
    for name, fn, addr in SENSORS:
        for attempt in range(2):       # 1 回の読み損じ（CRC）は読み直す
            try:
                t, h = fn(addr)
                if -40 <= t <= 100:
                    return t, h, name
            except OSError:
                break                  # その番地に何もない
            except ValueError:
                time.sleep(0.05)
    return None


def measure(now=None):
    now = now or datetime.now()
    cpu = cpu_temp()
    s = read_sensor()
    f = lambda v: "" if v is None else f"{v:.1f}"
    t, h, name = s if s else (None, None, "")
    return f"{now:%Y-%m-%d %H:%M},{f(cpu)},{f(t)},{f(h)},{name}"


def append_pending(line):
    lines = []
    if os.path.exists(PENDING):
        with open(PENDING) as fp:
            lines = [l for l in fp.read().splitlines() if l.strip()]
    lines = (lines + [line])[-MAX_PENDING:]
    with open(PENDING, "w") as fp:
        fp.write("\n".join(lines) + "\n")


def send_pending():
    if not os.path.exists(PENDING):
        return True
    with open(PENDING) as fp:
        data = fp.read()
    if not data.strip():
        os.remove(PENDING)
        return True
    import conoha_ssh
    r = conoha_ssh.ssh(f"mkdir -p ~/archive && cat >> {REMOTE_FILE}", data=data)
    if conoha_ssh.ok(r):
        os.remove(PENDING)
        return True
    return False


def _run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


SD_ERR_RE = re.compile(r"mmc0\b.*\b(?:error|timeout|timed out)\b|I/O error.*mmcblk|mmcblk.*I/O error|EXT4-fs error", re.I)


def health(root="/"):
    """SD カードの空きとエラー・メモリの空き・負荷。取れないものは入れない。
    （電圧不足は入れない。Pi Zero には見つける部品が無く、vcgencmd は常に 0x0 を返すため）"""
    h = {}
    try:
        v = os.statvfs(root)
        h["sd_total_mb"] = v.f_blocks * v.f_frsize // 1048576
        h["sd_free_mb"] = v.f_bavail * v.f_frsize // 1048576
    except OSError:
        pass
    n = None                       # ファイルシステムが見つけたエラーの累計（再起動しても残る）
    for p in glob.glob("/sys/fs/ext4/mmcblk*/errors_count"):
        try:
            with open(p) as f:
                n = (n or 0) + int(f.read())
        except (OSError, ValueError):
            pass
    if n is not None:
        h["sd_fs_errors"] = n
    log = _run(["sudo", "-n", "dmesg"])
    if log:                        # 今の起動から後の、カードの読み書きエラー
        h["sd_io_errors"] = sum(1 for l in log.splitlines() if SD_ERR_RE.search(l))
    try:
        with open("/proc/meminfo") as f:
            m = {l.split(":")[0]: int(l.split()[1]) for l in f if l.split()[1:2]}
        h["mem_pct"] = round(m["MemAvailable"] / m["MemTotal"] * 100)
    except (OSError, ValueError, KeyError, ZeroDivisionError):
        pass
    try:
        h["load15"] = round(os.getloadavg()[2], 2)
    except OSError:
        pass
    return h


def pi_status(now=None):
    """「今の状態」ページ用の Pi の状態。取れないものは入れない。"""
    now = now or datetime.now()
    st = {"time": f"{now:%Y-%m-%d %H:%M}"}
    try:
        with open("/proc/uptime") as f:
            boot = now.timestamp() - float(f.read().split()[0])
        st["boot"] = datetime.fromtimestamp(boot).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError):
        pass
    dev = ""
    for l in _run(["ip", "route", "show", "default"]).splitlines():
        if " dev " in l:
            dev = l.split(" dev ")[1].split()[0]
            break
    st["link"] = {"wwan0": "SIM", "ppp0": "SIM（PPP）", "eth0": "LAN"}.get(dev, "なし" if not dev else "その他")
    for l in _run(["sudo", "-n", "mmcli", "-m", "any", "-K"]).splitlines():
        k, _, v = l.partition(":")
        k, v = k.strip(), v.strip()
        if k == "modem.generic.signal-quality.value" and v.isdigit():
            st["signal"] = int(v)
        elif k == "modem.generic.access-technologies.value[1]" and v not in ("", "--"):
            st["tech"] = v.upper()
    try:
        import monthly_traffic as mt
        start = mt.period_start(now.date())
        daily = mt.daily_traffic(mt.IFACE)
        st["traffic_mb"] = round(sum(a + b for d, (a, b) in daily.items() if d >= start) / mt.MB)
        st["traffic_limit"] = mt.LIMIT_MB
        st["traffic_from"] = f"{start:%m/%d}"
    except Exception:
        pass
    try:
        st["retry"] = len([f for f in os.listdir(os.path.join(BASE, "retry")) if f.endswith(".jpg")])
    except OSError:
        st["retry"] = 0
    st.update(health())
    return st


def send_status(st):
    import conoha_ssh
    r = conoha_ssh.ssh("mkdir -p ~/archive && cat > ~/archive/pi_status.json.tmp"
                       " && mv ~/archive/pi_status.json.tmp ~/archive/pi_status.json",
                       data=json.dumps(st, ensure_ascii=False))
    return conoha_ssh.ok(r)


def install():
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    lines = [l for l in cur.splitlines() if l.strip() and "box_env.py" not in l]
    if CRON_LINE in cur.splitlines():
        return print("登録済み:", CRON_LINE)
    subprocess.run(["crontab", "-"], input="\n".join(lines + [CRON_LINE]) + "\n", text=True)
    print("登録しました:", CRON_LINE)


def main():
    if "--install" in sys.argv:
        return install()
    line = measure()
    if "--status" in sys.argv:
        return print(json.dumps(pi_status(), ensure_ascii=False, indent=1))
    if "--print" in sys.argv:
        _, cpu, t, h, name = line.split(",")
        print(f"CPU {cpu or '-'}℃ / 箱 " + (f"{t}℃・湿度 {h or '-'}%（{name}）" if name
                                          else "センサーなし"))
        return
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    append_pending(line)
    if send_pending():
        try:
            send_status(pi_status())
        except Exception as e:
            print(f"状態の送信に失敗: {e}")


if __name__ == "__main__":
    main()
