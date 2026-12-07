#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/node_setup.py  ―  ノード（Raspberry Pi 4 + E220-900JP）を調べる・整える

    ./lpwa.sh doctor              調べるだけ（設定は何も変えない）
    ./lpwa.sh doctor --no-radio   E220 を読まない（サービスを止めない）
    ./lpwa.sh setup 7             pi7 として、足りないところだけ直す（何度打ってもよい）

lpwa.sh が sudo で呼ぶ。Python の標準ライブラリだけで動く（.venv ができる前にも使うため）。

- E220 を読み書きするあいだ（約 6 秒）だけサービスを止め、失敗・Ctrl+C・SSH の切断でも
  必ず通常モード（M0/M1 = Low）に戻し、動いていたサービスは動かし直す
- 全台で同じにする値は config_code/fleet.ini だけに書く。グループ鍵は書かない（先頭 8 文字の
  ハッシュだけで照合する）。鍵は画面・ログ・コマンドの引数に出さない
- setup は、何かを変える前に setting.ini・state/（鍵）・config.txt を ~/adren-backup/ に控える

setting.ini の値と E220 の値が食い違うと、エラーが出ないまま通信だけが止まる（2026-11-24 の pi4）。
それを見つけるのがこの道具の一番の目的。
"""
from __future__ import annotations

import argparse
import configparser
import contextlib
import hashlib
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
from dataclasses import dataclass

SECTION = "E220-900JP"
SERVICE = "adphone-bridge"
SERIAL = "/dev/ttyS0"
PINS = (5, 6)                  # M0, M1

OK, WARN, NG, INFO = "OK", "注意", "NG", "情報"

EXIT_OK, EXIT_NG, EXIT_ABORT, EXIT_REBOOT = 0, 1, 2, 3


class Abort(Exception):
    """安全に続けられないときに、理由を出して止める。"""


# ════════════════════════════════════════════════════════════
#  OS とのやりとり（テストでは偽物に差し替える）
# ════════════════════════════════════════════════════════════
class TermiosSerial:
    """9600 8N1 の生のシリアル（pyserial なしで E220 と話すため）。"""

    def __init__(self, path: str):
        import termios
        self._t = termios
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            a = termios.tcgetattr(self.fd)
            a[0] = a[1] = a[3] = 0
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[4] = a[5] = termios.B9600
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, a)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except BaseException:
            os.close(self.fd)
            raise

    def flush_input(self) -> None:
        self._t.tcflush(self.fd, self._t.TCIFLUSH)

    def write(self, data: bytes) -> None:
        while data:
            data = data[os.write(self.fd, data):]
        self._t.tcdrain(self.fd)

    def read(self, n: int, timeout: float) -> bytes:
        import select
        out = b""
        end = time.monotonic() + timeout
        while len(out) < n:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                break
            try:
                got = os.read(self.fd, n - len(out))
            except BlockingIOError:
                continue
            if not got:
                break
            out += got
        return out

    def close(self) -> None:
        os.close(self.fd)


class System:
    def run(self, *cmd: str, timeout: float = 60.0, stream: bool = False) -> tuple[int, str]:
        """コマンドを実行して (終了コード, 出力) を返す。コマンドがなければ 127。"""
        env = {**os.environ, "LC_ALL": "C.UTF-8", "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"}
        try:
            p = subprocess.run(cmd, timeout=timeout, env=env, stdin=subprocess.DEVNULL, text=True,
                               errors="replace", stdout=None if stream else subprocess.PIPE,
                               stderr=None if stream else subprocess.STDOUT)
            return p.returncode, p.stdout or ""
        except FileNotFoundError:
            return 127, ""
        except subprocess.TimeoutExpired:
            return 124, "時間切れ（{:.0f} 秒）: {}".format(timeout, " ".join(cmd))

    def read(self, path: str) -> str | None:
        try:
            with open(path, encoding="utf-8", errors="replace", newline="") as f:
                return f.read()
        except OSError:
            return None

    def write(self, path: str, text: str, mode: int, owner: tuple[int, int] | None = None) -> None:
        """同じフォルダの一時ファイルに書いてから置き換える（途中で切れても元が残る）。"""
        tmp = path + ".tmp-setup"
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if not path.startswith("/boot/"):      # /boot/firmware は FAT で、権限を変えられない
                os.chmod(tmp, mode)
            if owner is not None and hasattr(os, "chown"):
                os.chown(tmp, *owner)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            raise

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def readlink(self, path: str) -> str | None:
        try:
            return os.readlink(path)
        except OSError:
            return None

    def listdir(self, path: str) -> list[str]:
        try:
            return os.listdir(path)
        except OSError:
            return []

    def open_serial(self, path: str):
        return TermiosSerial(path)

    def sleep(self, sec: float) -> None:
        time.sleep(sec)

    def ask(self, prompt: str) -> str:
        try:
            return input(prompt)
        except EOFError:
            return ""

    def ask_secret(self, prompt: str) -> str:
        import getpass
        try:
            return getpass.getpass(prompt)
        except EOFError:
            return ""

    def say(self, text: str = "") -> None:
        with contextlib.suppress(OSError):         # SSH が切れて書けなくても、後片付けを続ける
            print(text, flush=True)


@dataclass
class Paths:
    lpwa: str

    @property
    def root(self) -> str:
        return os.path.dirname(self.lpwa)

    @property
    def ini(self) -> str:
        return os.path.join(self.lpwa, "config_code", "setting.ini")

    @property
    def example(self) -> str:
        return self.ini + ".example"

    @property
    def fleet(self) -> str:
        return os.path.join(self.lpwa, "config_code", "fleet.ini")

    @property
    def state(self) -> str:
        return os.path.join(self.lpwa, "config_code", "state")

    @property
    def bridge_dir(self) -> str:
        return os.path.join(self.root, "ble_final_version")

    @property
    def bridge(self) -> str:
        return os.path.join(self.bridge_dir, "adphone_ble_lpwa_bridge.py")

    @property
    def venv_py(self) -> str:
        return os.path.join(self.bridge_dir, ".venv", "bin", "python3")


# ════════════════════════════════════════════════════════════
#  設定（setting.ini・fleet.ini・config.txt）
# ════════════════════════════════════════════════════════════
@dataclass
class Fleet:
    common: dict[str, str]      # 全台で同じにする値
    new: dict[str, str]         # 新しく setting.ini を作るときだけ入れる値
    key_sha8: str               # グループ鍵の照合用（空なら照合しない）


def parse_ini(text: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(text)
    return cp


def load_fleet(sysm: System, paths: Paths) -> Fleet:
    text = sysm.read(paths.fleet)
    if text is None:
        raise Abort("{} がありません。配布物を展開し直してください".format(paths.fleet))
    cp = parse_ini(text)
    return Fleet(dict(cp[SECTION]), dict(cp["new"]), cp.get("check", "group_key_sha8", fallback="").strip())


def key_sha8(key: str) -> str:
    """手順書の grep … | tr -d '[:space:]' | sha256sum | cut -c1-8 と同じ値。"""
    return hashlib.sha256(("group_key_hex=" + key).encode()).hexdigest()[:8]


def valid_key(key: str) -> bool:
    return re.fullmatch(r"[0-9a-fA-F]{64}", key) is not None


def set_ini_values(text: str, section: str, values: dict[str, str]) -> str:
    """section の中の key=value だけを書き換える。なければ section の最後に足す。ほかの行は変えない。"""
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n") if text else []
    start = next((i for i, ln in enumerate(lines) if ln.strip() == "[{}]".format(section)), None)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        start = len(lines)
        lines.append("[{}]".format(section))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    left = dict(values)
    for i in range(start + 1, end):
        m = re.match(r"\s*([^#;=:\s]+)\s*[=:]", lines[i])
        if m and m.group(1).lower() in left:
            k = m.group(1).lower()
            lines[i] = "{}={}".format(k, left.pop(k))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines[end:end] = ["{}={}".format(k, v) for k, v in left.items()]
    return "\n".join(lines) + "\n"


def boot_dir(sysm: System) -> str:
    return "/boot/firmware" if sysm.exists("/boot/firmware/config.txt") else "/boot"


def effective_lines(config_txt: str) -> list[str]:
    """Pi 4 に効く行（[all]・[pi4]・見出しの前）。"""
    out, on = [], True
    for ln in config_txt.replace("\r\n", "\n").split("\n"):
        s = ln.split("#", 1)[0].strip()
        m = re.fullmatch(r"\[(.+)\]", s)
        if m:
            on = m.group(1).strip().lower() in ("all", "pi4")
        elif s and on:
            out.append(s)
    return out


def gpio_low_at_boot(lines: list[str]) -> bool:
    """config.txt で GPIO5・6 が Low の出力になるか（後の行が優先）。"""
    state: dict[int, str] = {}
    for ln in lines:
        m = re.fullmatch(r"gpio=([0-9,\-]+)=(.+)", ln.replace(" ", ""))
        if not m:
            continue
        for part in m.group(1).split(","):
            a, _, b = part.partition("-")
            if a.isdigit() and (not b or b.isdigit()):
                for pin in range(int(a), int(b or a) + 1):
                    state[pin] = m.group(2)
    return all({"op", "dl"} <= set(state.get(p, "").split(",")) for p in PINS)


def append_config_lines(text: str, add: list[str]) -> str:
    """Pi 4 に必ず効くように、最後に [all] を付けて足す。"""
    body = text.replace("\r\n", "\n").rstrip("\n")
    return body + "\n\n[all]\n" + "\n".join(add) + "\n"


def serial_console(cmdline: str) -> bool:
    return any(re.match(r"console=(serial0|ttyS0|ttyAMA\d*)\b", w) for w in cmdline.split())


# ════════════════════════════════════════════════════════════
#  E220 のレジスタ（config_code/config_cui.py と同じ並び。テストで突き合わせる）
# ════════════════════════════════════════════════════════════
_UART = {1200: 0, 2400: 1, 4800: 2, 9600: 3, 19200: 4, 38400: 5, 57600: 6, 115200: 7}
_AIR = {(125, 5): 0b00000, (125, 6): 0b00100, (125, 7): 0b01000, (125, 8): 0b01100, (125, 9): 0b10000,
        (250, 5): 0b00001, (250, 6): 0b00101, (250, 7): 0b01001, (250, 8): 0b01101, (250, 9): 0b10001,
        (250, 10): 0b10101,
        (500, 5): 0b00010, (500, 6): 0b00110, (500, 7): 0b01010, (500, 8): 0b01110, (500, 9): 0b10010,
        (500, 10): 0b10110, (500, 11): 0b11010}
_SUB = {200: 0, 128: 1, 64: 2, 32: 3}
_POWER = {13: 1, 7: 2, 0: 3}
_WOR = {500: 0, 1000: 1, 1500: 2, 2000: 3, 2500: 4, 3000: 5, 3500: 6, 4000: 7}
_MAX_CH = {125: 36, 250: 35, 500: 29}
E220_KEYS = ("own_address", "baud_rate", "bw", "sf", "subpacket_size", "rssi_ambient_noise_flag",
             "transmitting_power", "own_channel", "rssi_byte_flag", "transmission_method_type",
             "wor_cycle", "encryption_key")


def expected_regs(v: dict[str, str]) -> bytes:
    """setting.ini の値 → E220 に書く 8 バイト。使えない値なら ValueError（黙って別の値にしない）。"""
    n = {}
    for k in E220_KEYS:
        try:
            n[k] = int(v[k])
        except KeyError:
            raise ValueError("{} がない".format(k)) from None
        except ValueError:
            raise ValueError("{} が数字でない（{!r}）".format(k, v[k])) from None

    def pick(key, table):
        if n[key] not in table:
            raise ValueError("{}={} は使えない".format(key, n[key]))
        return table[n[key]]
    if (n["bw"], n["sf"]) not in _AIR:
        raise ValueError("bw={}・sf={} の組は使えない".format(n["bw"], n["sf"]))
    if not 0 <= n["own_channel"] <= _MAX_CH[n["bw"]]:
        raise ValueError("own_channel={} は範囲外".format(n["own_channel"]))
    if not 0 <= n["own_address"] <= 0xFFFF or not 0 <= n["encryption_key"] <= 0xFFFF:
        raise ValueError("own_address・encryption_key は 0〜65535")
    reg0 = pick("baud_rate", _UART) << 5 | _AIR[(n["bw"], n["sf"])]
    reg1 = (pick("subpacket_size", _SUB) << 6 | pick("rssi_ambient_noise_flag", {0: 0, 1: 1}) << 5
            | pick("transmitting_power", _POWER))
    reg3 = (pick("rssi_byte_flag", {0: 0, 1: 1}) << 7 | pick("transmission_method_type", {1: 0, 2: 1}) << 6
            | pick("wor_cycle", _WOR))
    return bytes([n["own_address"] >> 8, n["own_address"] & 0xFF, reg0, reg1, n["own_channel"], reg3,
                  n["encryption_key"] >> 8, n["encryption_key"] & 0xFF])


def describe_regs(r: bytes) -> dict[str, str]:
    inv = lambda d, x: {v: k for k, v in d.items()}.get(x)  # noqa: E731
    air = inv(_AIR, r[2] & 0x1F)
    power = inv(_POWER, r[3] & 0x03)
    return {"UART": "{}bps".format(inv(_UART, r[2] >> 5)),
            "SF・帯域": "SF{1}・{0}kHz".format(*air) if air else "不明（{:#04x}）".format(r[2] & 0x1F),
            "パケット長": "{}バイト".format(inv(_SUB, r[3] >> 6)),
            "送信電力": "未設定" if power is None else "{}dBm".format(power),
            "チャンネル": str(r[4]),
            "RSSI": "有効" if r[5] & 0x80 else "無効",
            "送信モード": "Fixed" if r[5] & 0x40 else "Transparent（透過）",
            "WOR周期": "{}ms".format(inv(_WOR, r[5] & 0x07)),
            "環境雑音RSSI": "有効" if r[3] & 0x20 else "無効"}


def same_radio(have: bytes, want: bytes) -> bool:
    """通信に効く設定が同じか。アドレスは全体あてで送るので影響せず、暗号キーは読み出せない（常に 0）。"""
    return have[2:6] == want[2:6]


def radio_diff(have: bytes, want: bytes) -> str:
    h, w = describe_regs(have), describe_regs(want)
    d = ["{} {}→{}".format(k, h[k], w[k]) for k in w if h[k] != w[k]]
    return "、".join(d) or "予備のビットが違う（{} → {}）".format(have[2:6].hex(), want[2:6].hex())


def gpio_get(sysm: System, pin: int) -> tuple[str, str, str] | None:
    """(入出力, hi/lo, 役割)。読めなければ None。"""
    rc, out = sysm.run("pinctrl", "get", str(pin))
    m = re.search(r"^\s*{}:\s+(\S+).*\|\s*(hi|lo)\s*//\s*\S+\s*=\s*(\S+)".format(pin), out, re.M)
    return (m.group(1), m.group(2), m.group(3)) if rc == 0 and m else None


def service_active(sysm: System) -> bool:
    return sysm.run("systemctl", "is-active", SERVICE)[1].strip() in ("active", "activating", "reloading")


@contextlib.contextmanager
def _no_interrupt():
    """後片付けのあいだ、Ctrl+C や SSH の切断で止まらないようにする。"""
    saved = {}
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        s = getattr(signal, name, None)
        if s is not None:
            with contextlib.suppress(ValueError, OSError):
                saved[s] = signal.signal(s, signal.SIG_IGN)
    try:
        yield
    finally:
        for s, h in saved.items():
            with contextlib.suppress(ValueError, OSError, TypeError):
                signal.signal(s, h)


def set_normal_mode(sysm: System) -> bool:
    """E220 を通常モード（M0/M1 = Low）にする。"""
    for pin in PINS:
        sysm.run("pinctrl", "set", str(pin), "op", "dl")
    return all((g := gpio_get(sysm, p)) is not None and g[1] == "lo" for p in PINS)


@contextlib.contextmanager
def e220_session(sysm: System, restart: bool = True):
    """サービスを止めて E220 を設定モードにし、シリアルを渡す。抜けるときは必ず通常モードに戻す。"""
    was_active = service_active(sysm)
    ser = None
    try:
        if was_active:
            sysm.run("systemctl", "stop", SERVICE, timeout=40)
        rc, out = sysm.run("pgrep", "-af", r"adphone_ble_lpwa_bridge\.py|mesh_node\.py")
        if rc == 0 and out.strip():
            raise Abort("ほかのプログラムが E220 を使っています。止めてからやり直してください: "
                        + out.strip().splitlines()[0])
        ser = sysm.open_serial(SERIAL)
        for pin in PINS:
            sysm.run("pinctrl", "set", str(pin), "op", "dh")
        low = [p for p in PINS if (g := gpio_get(sysm, p)) is None or g[1] != "hi"]
        if low:
            raise Abort("GPIO{} が High になりません（外から Low に引かれているか、配線・HAT の異常）。"
                        "電源を切って配線を確かめてください".format("・".join(map(str, low))))
        sysm.sleep(1.0)
        yield ser
    finally:
        with _no_interrupt():
            if not set_normal_mode(sysm):
                sysm.say("[NG] E220 を通常モードに戻せません。pinctrl set 5 op dl && pinctrl set 6 op dl を打ってください")
            sysm.sleep(0.5)
            if ser is not None:
                with contextlib.suppress(Exception):
                    ser.close()
            if was_active and restart:
                sysm.run("systemctl", "start", SERVICE, timeout=40)


def _command(ser, cmd: bytes) -> bytes | None:
    """コマンドを送り、8 バイトの値を返す。応答がなければ None。"""
    for _ in range(3):
        ser.flush_input()
        ser.write(cmd)
        got = ser.read(11, 1.5)
        if len(got) == 11 and got[:3] == b"\xc1\x00\x08":
            return got[3:]
    return None


def read_regs(ser) -> bytes | None:
    return _command(ser, b"\xc1\x00\x08")


def write_regs(ser, regs: bytes) -> bytes | None:
    """書き込んで読み直した値を返す。応答がなければ None。"""
    if _command(ser, b"\xc0\x00\x08" + regs) is None:
        return None
    return read_regs(ser)


def txd_driven(sysm: System) -> bool | None:
    """E220 の TXD が GPIO15 を High にしているか（プルダウンしても High のままか）。"""
    sysm.run("pinctrl", "set", "15", "pd")
    try:
        sysm.sleep(0.3)
        g = gpio_get(sysm, 15)
    finally:
        sysm.run("pinctrl", "set", "15", "pu")
    return None if g is None else g[1] == "hi"


# ════════════════════════════════════════════════════════════
#  doctor: 調べる
# ════════════════════════════════════════════════════════════
@dataclass
class Result:
    status: str
    name: str
    detail: str = ""
    fix: str = ""


SETUP_FIX = "./lpwa.sh setup <番号>"
NOT_INSTALLED = "登録されていない"


class Node:
    """1 台分の状態を読む。読むだけで、何も変えない（check_e220 だけサービスを一度止める）。"""

    def __init__(self, sysm: System, paths: Paths, fleet: Fleet):
        self.sys, self.paths, self.fleet = sysm, paths, fleet
        self.ini_text = sysm.read(paths.ini)
        self.ini: configparser.ConfigParser | None = None
        self.ini_error = ""
        if self.ini_text is not None:
            try:
                self.ini = parse_ini(self.ini_text)
                if not self.ini.has_section(SECTION):
                    self.ini, self.ini_error = None, "[{}] の見出しがない".format(SECTION)
            except configparser.Error as e:
                # e には行の中身が入りうる（鍵を出さない）ので、種類と行番号だけ出す
                line = getattr(e, "lineno", None)
                self.ini_error = "{}{}".format(type(e).__name__, "（{} 行目）".format(line) if line else "")

    def value(self, key: str, default: str = "") -> str:
        return self.ini.get(SECTION, key, fallback=default).strip() if self.ini is not None else default

    def radio_values(self) -> dict[str, str]:
        return dict(self.ini[SECTION]) if self.ini is not None else {}

    # ── 版・OS ──────────────────────────────────────────────
    def version(self) -> str:
        v = (self.sys.read(os.path.join(self.paths.lpwa, "VERSION")) or "").strip()
        return "不明" if not v else "開発版（配布物ではない）" if "$Format" in v else v

    def check_system(self) -> list[Result]:
        rs = [Result(INFO, "版", self.version())]
        py = "{}.{}".format(*sys.version_info[:2])
        rs.append(Result(OK if sys.version_info >= (3, 11) else NG, "Python", py,
                         "" if sys.version_info >= (3, 11) else "新しい Raspberry Pi OS（64-bit）を入れ直す"))
        arch = self.sys.run("uname", "-m")[1].strip()
        rs.append(Result(OK if arch == "aarch64" else WARN, "OS の種類", arch or "不明",
                         "" if arch == "aarch64" else "64-bit の Raspberry Pi OS を使う"))
        return rs

    # ── シリアル・GPIO・Bluetooth ───────────────────────────
    def config_txt(self) -> str:
        return self.sys.read(boot_dir(self.sys) + "/config.txt") or ""

    def serial_config_ok(self) -> bool:
        boot_cmd = self.sys.read(boot_dir(self.sys) + "/cmdline.txt") or ""
        return "enable_uart=1" in effective_lines(self.config_txt()) and not serial_console(boot_cmd)

    def serial_running_ok(self) -> bool:
        g14, g15 = gpio_get(self.sys, 14), gpio_get(self.sys, 15)
        return (self.sys.exists(SERIAL) and g14 is not None and g14[2] == "TXD1"
                and g15 is not None and g15[2] == "RXD1"
                and not serial_console(self.sys.read("/proc/cmdline") or "")
                and self.sys.run("systemctl", "is-active", "serial-getty@ttyS0")[1].strip() != "active")

    def gnss_port(self) -> str:
        return self.ini.get("GNSS", "port", fallback="").strip() if self.ini is not None else ""

    def check_hardware(self) -> list[Result]:
        rs = []
        if not self.serial_config_ok():
            rs.append(Result(NG, "シリアルの設定", "config.txt・cmdline.txt で有効になっていない", SETUP_FIX))
        elif not self.serial_running_ok():
            rs.append(Result(NG, "シリアル", "設定は正しいが、まだ効いていない", "sudo reboot"))
        else:
            rs.append(Result(OK, "シリアル", "{}（GPIO14・15）".format(SERIAL)))
        boot_low = gpio_low_at_boot(effective_lines(self.config_txt()))
        now = [gpio_get(self.sys, p) for p in PINS]
        if None in now:
            rs.append(Result(NG, "E220 のモード", "pinctrl で GPIO を読めない", "新しい Raspberry Pi OS を使う"))
        elif any(g[1] != "lo" for g in now):
            rs.append(Result(NG, "E220 のモード", "通常モードでない（GPIO5={}・GPIO6={}）。送受信できない".format(
                now[0][1], now[1][1]), SETUP_FIX))
        else:
            rs.append(Result(OK, "E220 のモード", "通常モード（GPIO5・6 とも lo）"))
        rs.append(Result(OK, "起動時のモード設定", "config.txt に gpio=5,6=op,dl") if boot_low else
                  Result(NG, "起動時のモード設定", "config.txt に gpio=5,6=op,dl がない（再起動すると通じなくなる）", SETUP_FIX))
        rs.append(self._check_bluetooth())
        port = self.gnss_port()
        if port:
            ama = sorted(d for d in self.sys.listdir("/dev") if d.startswith("ttyAMA"))
            rs.append(Result(OK, "GNSS", port) if self.sys.exists(port) else
                      Result(NG, "GNSS", "{} がない（あるもの: {}）".format(port, "・".join(ama) or "なし"),
                             "setup --gnss のあと再起動。L76K がなければ setting.ini の port= を空にする"))
        return rs

    def bluetooth_ok(self) -> bool:
        return ("Soft blocked: yes" not in self.sys.run("rfkill", "list", "bluetooth")[1]
                and "Powered: yes" in self.sys.run("bluetoothctl", "show")[1])

    def _check_bluetooth(self) -> Result:
        return (Result(OK, "Bluetooth") if self.bluetooth_ok()
                else Result(NG, "Bluetooth", "止まっている・ブロックされている", SETUP_FIX))

    # ── ライブラリ・設定・鍵 ────────────────────────────────
    def venv_ok(self) -> bool:
        return (self.sys.exists(self.paths.venv_py) and self.sys.run(
            self.paths.venv_py, "-c", "import bless, bleak, serial, cryptography", timeout=60)[0] == 0)

    def ini_problems(self) -> list[str]:
        """setting.ini の、setup が自動で直さない・直すと危ない問題。"""
        if self.ini is None:
            return []
        bad = []
        if self.ini_text.startswith("﻿"):
            bad.append("先頭に BOM がある")
        for sec in self.ini.sections():
            for k, v in self.ini.items(sec):
                if ("#" in v or ";" in v) and k != "group_key_hex":
                    bad.append("{} の値の後ろにコメントがある".format(k))
        for k in ("msg_dedup", "resend_on_recovery", "own_address", "sf", "group_key_hex"):
            for sec in self.ini.sections():
                if sec != SECTION and self.ini.has_option(sec, k):
                    bad.append("{} が [{}] の中にある（[{}] に移す）".format(k, sec, SECTION))
        return bad

    def address(self) -> int | None:
        v = self.value("own_address")
        return int(v) if v.isdigit() and 1 <= int(v) <= 65534 else None

    def fleet_diff(self) -> dict[str, tuple[str, str]]:
        return {k: (self.value(k, "(なし)"), want) for k, want in self.fleet.common.items()
                if self.value(k) != want}

    def key_state(self) -> str:
        """ok / empty / broken / other（全台の鍵と違う）"""
        key = self.value("group_key_hex")
        if not key:
            return "empty"
        if not valid_key(key):
            return "broken"
        return "ok" if not self.fleet.key_sha8 or key_sha8(key) == self.fleet.key_sha8 else "other"

    def check_settings(self) -> list[Result]:
        rs = [Result(OK, "ライブラリ（.venv）") if self.venv_ok() else
              Result(NG, "ライブラリ（.venv）", "ない・足りない", SETUP_FIX)]
        if self.ini_text is None:
            return rs + [Result(NG, "setting.ini", "ない", SETUP_FIX)]
        if self.ini is None:
            return rs + [Result(NG, "setting.ini", "読めない: " + self.ini_error, "その行を直す")]
        for p in self.ini_problems():
            rs.append(Result(NG, "setting.ini", p, "nano で直す"))
        addr = self.address()
        rs.append(Result(OK, "番号と名前", "{}・{}".format(addr, self.value("node_name") or "（名前なし）")) if addr else
                  Result(NG, "番号と名前", "own_address={!r} は使えない（1〜65534）".format(self.value("own_address")), SETUP_FIX))
        diff = self.fleet_diff()
        rs.append(Result(OK, "全台共通の値", "SF{}・{}kHz・チャンネル{}".format(
            self.value("sf"), self.value("bw"), self.value("own_channel"))) if not diff else
                  Result(NG, "全台共通の値", "、".join("{} {}→{}".format(k, a, b) for k, (a, b) in diff.items()), SETUP_FIX))
        ks = self.key_state()
        sha = key_sha8(self.value("group_key_hex")) if ks in ("ok", "other") else ""
        rs.append({"ok": Result(OK, "グループ鍵", "照合の 8 文字 {}".format(sha)),
                   "empty": Result(NG, "グループ鍵", "空（全体あてを送れない）", SETUP_FIX),
                   "broken": Result(NG, "グループ鍵", "64 桁の 16 進数でない", SETUP_FIX),
                   "other": Result(NG, "グループ鍵", "全台の鍵と違う（{}、正しくは {}）。全体あてが届かない".format(
                       sha, self.fleet.key_sha8), SETUP_FIX)}[ks])
        rs.append(Result(INFO, "R1・R2", "msg_dedup={}・resend_on_recovery={}".format(
            self.value("msg_dedup", "off"), self.value("resend_on_recovery", "off"))))
        return rs

    # ── E220 本体 ───────────────────────────────────────────
    def check_e220(self) -> Result:
        try:
            want = expected_regs(self.radio_values())
        except ValueError as e:
            return Result(NG, "E220 本体", "setting.ini と比べられない: {}".format(e), SETUP_FIX)
        if not self.serial_running_ok():
            return Result(NG, "E220 本体", "シリアルが使えないので読めない", "シリアルの行を先に直す")
        try:
            with e220_session(self.sys) as ser:
                have = read_regs(ser)
        except (Abort, OSError) as e:
            return Result(NG, "E220 本体", str(e))
        if have is None:
            return self.no_response()
        return self.compare(have, want)

    def no_response(self) -> Result:
        """E220 が応答しないとき（通常モードに戻した後に呼ぶ）。サービスが動いていれば TXD は調べない。"""
        txd = None if service_active(self.sys) else txd_driven(self.sys)
        hint = {True: "TXD は来ている。", False: "TXD が来ていない（電源か配線）。", None: ""}[txd]
        return Result(NG, "E220 本体", "応答しない。" + hint,
                      "sudo poweroff → 電源ケーブルを抜いて 10 秒 → 入れ直す（reboot では E220 の電源が切れない）。"
                      "だめなら配線・HAT を確かめる")

    @staticmethod
    def compare(have: bytes, want: bytes) -> Result:
        if same_radio(have, want):
            d = describe_regs(have)
            return Result(OK, "E220 本体", "{}・チャンネル{}・{}・{}（setting.ini と同じ）".format(
                d["SF・帯域"], d["チャンネル"], d["送信電力"], d["送信モード"]))
        return Result(NG, "E220 本体", "setting.ini と違うので通じない: " + radio_diff(have, want), SETUP_FIX)

    # ── サービス ────────────────────────────────────────────
    def unit_problem(self) -> str:
        rc, unit = self.sys.run("systemctl", "cat", SERVICE)
        if rc != 0:
            return NOT_INSTALLED
        if len(re.findall(r"^ExecStartPre=-?\S*pinctrl set [56] op dl", unit, re.M)) < 2:
            return "起動前に E220 を通常モードにする設定がない（古い版で登録された）"
        if "ExecStart={} -B {}".format(self.paths.venv_py, self.paths.bridge) not in unit:
            return "別の場所のプログラムか、.venv でない Python で登録されている"
        if self.sys.run("systemctl", "is-enabled", SERVICE)[1].strip() != "enabled":
            return "電源 ON で自動起動しない"
        return ""

    def stale(self) -> bool:
        """プログラムを入れ替えた後、サービスを再起動していないか。"""
        rc, out = self.sys.run("systemctl", "show", "-p", "ActiveEnterTimestamp", "--value",
                               "--timestamp=unix", SERVICE)
        m = re.match(r"@(\d+)", out.strip())
        if rc != 0 or not m:
            return False
        newest = 0.0
        for d in (os.path.join(self.paths.lpwa, "mesh"), self.paths.lpwa, self.paths.bridge_dir,
                  os.path.dirname(self.paths.ini)):
            for f in (os.listdir(d) if os.path.isdir(d) else []):
                if f.endswith(".py") or f == "setting.ini":
                    newest = max(newest, os.stat(os.path.join(d, f)).st_ctime)
        return newest > int(m.group(1)) + 1

    def check_service(self) -> list[Result]:
        bad = self.unit_problem()
        rs = [Result(NG, "自動起動", bad, SETUP_FIX) if bad else Result(OK, "自動起動")]
        if bad == NOT_INSTALLED:
            return rs
        if not service_active(self.sys):
            rs.append(Result(NG, "サービス", "動いていない", "./lpwa.sh service start のあと ./lpwa.sh service log"))
        elif self.stale():
            rs.append(Result(WARN, "サービス", "プログラムか設定を変えた後、再起動していない", "./lpwa.sh service restart"))
        else:
            rs.append(Result(OK, "サービス", "動いている"))
        if not self.sys.exists(os.path.join(self.paths.state, "identity.key")):
            rs.append(Result(WARN, "この Pi の鍵", "まだない（初めて起動すると作られる）"))
        return rs

    def check_traffic(self) -> list[Result]:
        _, log = self.sys.run("journalctl", "-u", SERVICE, "--since", "-20min", "-o", "cat", "--no-pager")
        rs = []
        for a in sorted(set(re.findall(r"(0x[0-9A-F]{4}) が登録済みと違う鍵", log))):
            rs.append(Result(NG, "鍵の食い違い", "{} が登録済みと違う鍵で名乗っている（番号の重なり・入れ替え）".format(a),
                             "番号が重なっていないか担当者に確かめる"))
        heard, both = parse_traffic(log, self.address())
        for a, (n, rssi) in sorted(heard.items()):
            rs.append(Result(OK, "電波の受信", "{} から直接 {} 回（最後 {}）{}".format(
                "0x{:04X}".format(a), n, "{} dBm".format(rssi) if rssi is not None else "強さ不明",
                "。相手もこの Pi の電波を受けている" if a in both else "")))
        if not heard:
            rs.append(Result(WARN, "電波の受信", "直近 20 分に 0 回",
                             "ほかの Pi の近くで、相手のサービスを再起動して 1 分待つ"))
        return rs


def parse_traffic(log: str, own: int | None) -> tuple[dict[int, tuple[int, int | None]], set[int]]:
    """受信のログ（lora_e220_b の [LoRa Recv]）から、電波を直接出したノードごとの (回数, 最後の RSSI) と、
    この Pi の電波を中継したノード（= この Pi の電波も届いている相手）を返す。

    ログにはパケットの先頭 30 バイトがある。形式は mesh/packet.py・mesh/rangetest.py（テストで突き合わせる）。
    """
    heard: dict[int, tuple[int, int | None]] = {}
    both: set[int] = set()
    rssi: int | None = None
    for line in log.splitlines():
        m = re.search(r"\[LoRa Recv\] RSSI: (-?\d+) dBm", line)
        if m:
            rssi = int(m.group(1))
            continue
        m = re.search(r"\[LoRa Recv\] \d+ bytes: ([0-9a-f]+)", line)
        if not m:
            continue
        got, rssi = rssi, None
        raw = bytes.fromhex(m.group(1)[:len(m.group(1)) // 2 * 2])
        src = hop = None
        if len(raw) >= 14 and raw[0] == 0x02:
            src, _, _, limit, start, flags, n = struct.unpack("!HHIBBBB", raw[2:14])
            path = [struct.unpack("!H", raw[i:i + 2])[0] for i in range(14, min(len(raw) - 2, 14 + 3 * n), 3)]
            i = start - limit - 1 if flags & 0x02 else n - 1      # DIRECT は path が経路そのもの
            hop = src if i < 0 else (path[i] if i < len(path) else None)
        elif len(raw) >= 4 and raw[0] == 0x52:                    # 距離テスト（中継しない）
            src = hop = struct.unpack("!H", raw[2:4])[0]
        if hop is None or hop == own:
            continue
        heard[hop] = (heard.get(hop, (0, None))[0] + 1, got)
        if src == own:
            both.add(hop)
    return heard, both


def run_doctor(sysm: System, paths: Paths, radio: bool = True, e220: Result | None = None) -> int:
    fleet = load_fleet(sysm, paths)
    node = Node(sysm, paths, fleet)
    if e220 is None and radio:
        sysm.say("E220 を読むため、サービスを数秒止めます（スマホの接続は一度切れます）…")
    rs = node.check_system() + node.check_hardware() + node.check_settings()
    if e220 is not None:
        rs.append(e220)
    elif radio:
        rs.append(node.check_e220())
    else:
        rs.append(Result(INFO, "E220 本体", "読んでいない（--no-radio）"))
    rs += node.check_service() + node.check_traffic()
    host = sysm.run("hostname")[1].strip()
    sysm.say("\n===== 診断の結果（{}）=====".format(host or "ホスト名不明"))
    for r in rs:
        sysm.say("[{}] {}{}".format(r.status, r.name, "： " + r.detail if r.detail else ""))
        if r.fix and r.status in (NG, WARN):
            sysm.say("        → " + r.fix)
    ng, warn = sum(r.status == NG for r in rs), sum(r.status == WARN for r in rs)
    sysm.say("===== NG {} 件・注意 {} 件 =====".format(ng, warn))
    sysm.say("この結果に鍵は入っていません。そのまま送ってかまいません。")
    return EXIT_NG if ng else EXIT_OK


# ════════════════════════════════════════════════════════════
#  setup: 足りないところだけ直す
# ════════════════════════════════════════════════════════════
@dataclass
class Options:
    number: int | None = None
    yes: bool = False
    gnss: bool | None = None
    key_file: str | None = None
    change_address: bool = False


class Setup:
    def __init__(self, sysm: System, paths: Paths, opt: Options,
                 owner: tuple[int, int] | None, owner_name: str | None, home: str):
        self.sys, self.paths, self.opt = sysm, paths, opt
        self.owner, self.owner_name, self.home = owner, owner_name, home
        self.fleet = load_fleet(sysm, paths)
        self.node = Node(sysm, paths, self.fleet)
        self.backup_dir: str | None = None
        self.changed: list[str] = []

    # ── 入口 ────────────────────────────────────────────────
    def run(self) -> int:
        self.preflight()
        new_ini, ini_notes = self.plan_ini()
        cfg_add = self.plan_config_txt(new_ini)
        serial = not self.node.serial_config_ok()
        bt = not self.node.bluetooth_ok()
        venv = not self.node.venv_ok()
        plan = []
        if serial:
            plan.append("シリアルを有効にする（raspi-config。再起動が要る）")
        plan += ["config.txt に {} を足す".format(a) for a in cfg_add]
        if bt:
            plan.append("Bluetooth を使えるようにする")
        if venv:
            plan.append("ライブラリ（.venv）を入れる（インターネットが要る。数分かかる）")
        plan += ini_notes
        unit = self.node.unit_problem()
        if unit:
            plan.append("自動起動に登録し直す（{}）".format(unit))
        self.sys.say("\n{} を整えます。変えること:".format("pi{}".format(self.number)))
        for p in plan or ["（設定の変更はなし）"]:
            self.sys.say("  - " + p)
        self.sys.say("  - E220 を読み、setting.ini と違うときだけ書き込む（サービスを数秒止める）")
        if not self.confirm("進めますか？"):
            raise Abort("何も変えずに終わりました")

        if plan:
            self.backup()
        if serial:
            self.enable_serial()
        if cfg_add:
            self.write_config_txt(cfg_add)
        if bt:
            self.enable_bluetooth()
        if venv:
            self.make_venv()
        if new_ini is not None:
            self.sys.write(self.paths.ini, new_ini, 0o600, self.owner)
            self.changed.append("setting.ini")
            self.node = Node(self.sys, self.paths, self.fleet)
        if not self.node.serial_running_ok():
            self.sys.say("\nここまで終わりました。再起動してから、同じコマンドをもう一度打ってください:")
            self.sys.say("    sudo reboot")
            self.sys.say("    cd {} && ./lpwa.sh setup {}".format(self.paths.lpwa, self.number))
            return EXIT_REBOOT
        e220 = self.fix_e220()
        self.fix_service()
        if not self.changed:
            self.sys.say("\n変更はありませんでした。")
        rc = run_doctor(self.sys, self.paths, e220=e220)
        gp = self.node.gnss_port()
        if gp and not self.sys.exists(gp) and any(a.startswith("dtoverlay=uart5") for a in cfg_add):
            self.sys.say("GNSS を使うには、再起動が要ります（sudo reboot）。")
            return EXIT_REBOOT
        return rc

    def confirm(self, q: str) -> bool:
        return self.opt.yes or self.sys.ask(q + " [y/N] ").strip().lower() in ("y", "yes")

    def preflight(self) -> None:
        if self.sys.run("uname", "-m")[1].strip() != "aarch64" or sys.version_info < (3, 11):
            raise Abort("64-bit の新しい Raspberry Pi OS（Python 3.11 以上）で使ってください")
        if gpio_get(self.sys, PINS[0]) is None:
            raise Abort("pinctrl で GPIO を読めません。新しい Raspberry Pi OS で使ってください")
        if not self.sys.exists(boot_dir(self.sys) + "/config.txt"):
            raise Abort("config.txt が見つかりません")
        if self.node.ini_text is not None and self.node.ini is None:
            raise Abort("setting.ini を読めません（{}）。直してからやり直してください".format(self.node.ini_error))
        bad = self.node.ini_problems()
        if bad:
            raise Abort("setting.ini を直してからやり直してください: " + "、".join(bad))
        have, want = self.node.address(), self.opt.number
        if self.node.ini is None and want is None:
            raise Abort("初めての Pi では番号を付けてください（例: ./lpwa.sh setup 7）")
        if have is not None and want is not None and have != want and not self.opt.change_address:
            raise Abort("この Pi の番号は {} です（{} を指定されました）。番号を変えるなら --change-address を付けてください。"
                        "別の Pi で打っていませんか？".format(have, want))
        self.number = want if want is not None else have
        if self.number is None:
            raise Abort("own_address が正しくありません。番号を付けてください（例: ./lpwa.sh setup 7）")

    # ── 計画 ────────────────────────────────────────────────
    def plan_ini(self) -> tuple[str | None, list[str]]:
        """(新しい setting.ini の中身 or None, 変えることの説明)。鍵が要るときはここで聞く。"""
        node, notes = self.node, []
        values: dict[str, str] = {}
        if node.ini is None:
            base = self.sys.read(self.paths.example)
            if base is None:
                raise Abort("{} がありません。配布物を展開し直してください".format(self.paths.example))
            values.update(self.fleet.new)
            values.update(self.fleet.common)
            values.update(own_address=str(self.number), node_name="pi{}".format(self.number))
            notes.append("setting.ini を新しく作る（番号 {}、SF{}・チャンネル{}）".format(
                self.number, self.fleet.common["sf"], self.fleet.common["own_channel"]))
            key = "empty"
        else:
            base = node.ini_text
            if node.address() != self.number:
                values["own_address"] = str(self.number)
                notes.append("番号を {} → {} に変える".format(node.value("own_address") or "空", self.number))
            if not node.value("node_name") or (node.address() != self.number and re.fullmatch(
                    r"pi\d+", node.value("node_name"))):
                values["node_name"] = "pi{}".format(self.number)
                notes.append("名前を pi{} にする".format(self.number))
            for k, (a, b) in node.fleet_diff().items():
                values[k] = b
                notes.append("setting.ini の {} を {} → {} にする".format(k, a, b))
            key = node.key_state()
        if key != "ok":
            values["group_key_hex"] = self.get_key(key)
            notes.append("グループ鍵を入れる（照合の 8 文字 {}）".format(key_sha8(values["group_key_hex"])))
        text = set_ini_values(base, SECTION, values) if values else base
        if self.want_gnss() and not node.gnss_port():
            text = set_ini_values(text, "GNSS", {"port": "/dev/ttyAMA5", "baud": "9600"})
            notes.append("GNSS を /dev/ttyAMA5 で使う")
        elif self.opt.gnss is False and node.gnss_port():
            text = set_ini_values(text, "GNSS", {"port": ""})
            notes.append("GNSS を使わない設定にする")
        return (text if notes else None), notes

    def want_gnss(self) -> bool:
        if self.opt.gnss is None:
            if self.node.ini is not None:
                self.opt.gnss = None if not self.node.gnss_port() else True
            else:
                self.opt.gnss = (not self.opt.yes and self.sys.ask(
                    "この Pi に L76K（GNSS）は付いていますか？ [y/N] ").strip().lower() in ("y", "yes"))
        return self.opt.gnss is True

    def get_key(self, why: str) -> str:
        head = {"empty": "グループ鍵がありません。", "broken": "グループ鍵の形が正しくありません。",
                "other": "グループ鍵が全台の鍵と違います。"}[why]
        if self.opt.key_file:
            text = self.sys.read(self.opt.key_file)
            if text is None:
                raise Abort("{} を読めません".format(self.opt.key_file))
            m = re.search(r"^\s*group_key_hex\s*=\s*([0-9a-fA-F]{64})\s*$", text, re.M)
            return self._checked(m.group(1) if m else text.strip())
        self.sys.say(head + "動いている Pi（pi1 など）で次を打ち、出た 1 行を貼ってください（この画面には出ません）:")
        self.sys.say("    grep '^group_key_hex=' ~/adren/lpwa/config_code/setting.ini")
        s = self.sys.ask_secret("グループ鍵: ").strip()
        return self._checked(s.split("=", 1)[1].strip() if "=" in s else s)

    def _checked(self, key: str) -> str:
        if not valid_key(key):
            raise Abort("グループ鍵は 64 桁の 16 進数です。何も変えていません")
        key = key.lower()
        if self.fleet.key_sha8 and key_sha8(key) != self.fleet.key_sha8:
            raise Abort("グループ鍵が全台の鍵と違います（照合 {}、正しくは {}）。何も変えていません".format(
                key_sha8(key), self.fleet.key_sha8))
        return key

    def plan_config_txt(self, new_ini: str | None) -> list[str]:
        lines = effective_lines(self.node.config_txt())
        add = [] if gpio_low_at_boot(lines) else ["gpio=5,6=op,dl"]
        port = (parse_ini(new_ini).get("GNSS", "port", fallback="").strip() if new_ini is not None
                else self.node.gnss_port())
        if port and not any(re.match(r"dtoverlay=uart5\b", ln) for ln in lines):
            add.append("dtoverlay=uart5")
        return add

    # ── 直す ────────────────────────────────────────────────
    def backup(self) -> None:
        """setting.ini・state/（鍵）・config.txt を控える。鍵が控えに入ったことを確かめてから先に進む。"""
        base = os.path.join(self.home, "adren-backup")
        os.makedirs(base, mode=0o700, exist_ok=True)
        stamp, i = time.strftime("%Y%m%d-%H%M%S"), 1
        while True:         # 時計が戻っていても、前の控えに上書きしない
            dest = os.path.join(base, stamp if i == 1 else "{}-{}".format(stamp, i))
            try:
                os.mkdir(dest, mode=0o700)
                break
            except FileExistsError:
                i += 1
        if os.path.exists(self.paths.ini):
            shutil.copy2(self.paths.ini, dest)
        if os.path.isdir(self.paths.state):
            shutil.copytree(self.paths.state, os.path.join(dest, "state"))
            key = os.path.join(self.paths.state, "identity.key")
            if os.path.exists(key):
                with open(key, "rb") as a, open(os.path.join(dest, "state", "identity.key"), "rb") as b:
                    if a.read() != b.read():
                        raise Abort("鍵の控えを確かめられません。何も変えていません")
        for name in ("config.txt", "cmdline.txt"):
            text = self.sys.read(boot_dir(self.sys) + "/" + name)
            if text is not None:
                with open(os.path.join(dest, name), "w", encoding="utf-8", newline="") as f:
                    f.write(text)
        self.backup_dir = dest
        self.sys.say("控え: {}（鍵が入っているので、ほかの Pi に写さない）".format(dest))

    def enable_serial(self) -> None:
        for what, v in (("do_serial_cons", "1"), ("do_serial_hw", "0")):
            rc, out = self.sys.run("raspi-config", "nonint", what, v)
            if rc != 0:
                raise Abort("raspi-config {} に失敗しました: {}".format(what, out.strip()[-200:]))
        if not self.node.serial_config_ok():
            raise Abort("シリアルを有効にできませんでした。sudo raspi-config の Interface Options → Serial Port で、"
                        "ログインシェル「いいえ」・ハードウェア「はい」にしてください")
        self.changed.append("シリアル")

    def write_config_txt(self, add: list[str]) -> None:
        path = boot_dir(self.sys) + "/config.txt"
        self.sys.write(path, append_config_lines(self.node.config_txt(), add), 0o755)
        if not set(add) <= set(effective_lines(self.node.config_txt())):
            raise Abort("config.txt に書けませんでした")
        self.changed.append("config.txt")

    def enable_bluetooth(self) -> None:
        self.sys.run("rfkill", "unblock", "bluetooth")
        self.sys.sleep(1.0)
        self.sys.run("bluetoothctl", "power", "on")
        self.sys.sleep(1.0)
        self.changed.append("Bluetooth")

    def make_venv(self) -> None:
        as_user = ("sudo", "-H", "-u", self.owner_name) if self.owner_name else ()
        venv = os.path.join(self.paths.bridge_dir, ".venv")
        self.sys.say("ライブラリを入れています（数分かかります）…")
        if not self.sys.exists(self.paths.venv_py):
            if self.sys.run(*as_user, "python3", "-m", "venv", venv, timeout=300, stream=True)[0] != 0:
                raise Abort("仮想環境を作れません。sudo apt install python3-venv のあと、やり直してください")
        rc, _ = self.sys.run(*as_user, os.path.join(venv, "bin", "python3"), "-m", "pip", "install", "-r",
                             os.path.join(self.paths.bridge_dir, "requirements.txt"), timeout=1800, stream=True)
        if rc != 0 or not self.node.venv_ok():
            raise Abort("ライブラリを入れられません。インターネットにつながっているか確かめて、もう一度打ってください")
        self.changed.append(".venv")

    def fix_e220(self) -> Result:
        node = self.node
        try:
            want = expected_regs(node.radio_values())
        except ValueError as e:
            raise Abort("setting.ini の値が使えません: {}".format(e)) from None
        self.sys.say("E220 を読んでいます（サービスを数秒止めます）…")
        wrote = False
        with e220_session(self.sys) as ser:
            have = read_regs(ser)
            if have is not None and not same_radio(have, want):
                if self.backup_dir is None:
                    self.backup()
                self.sys.say("E220 に書き込みます: " + radio_diff(have, want))
                have, wrote = write_regs(ser, want), True
        if have is None:
            return (Result(NG, "E220 本体", "書き込みの途中で応答しなくなった", "もう一度 setup を打つ") if wrote
                    else node.no_response())
        r = node.compare(have, want)
        if wrote and r.status == OK:
            self.changed.append("E220")
        elif wrote:
            r.detail = "書き込んだのに変わらない: " + r.detail
        return r

    def fix_service(self) -> None:
        if self.node.unit_problem():
            rc, out = self.sys.run("bash", os.path.join(self.paths.lpwa, "lpwa.sh"), "service", "install", timeout=90)
            bad = self.node.unit_problem()
            if bad:
                raise Abort("自動起動に登録できません（{}）: {}".format(bad, out.strip()[-300:]))
            self.changed.append("自動起動")
        if self.changed or self.node.stale() or not service_active(self.sys):
            self.sys.say("サービスを再起動しています…")
            self.sys.run("systemctl", "restart", SERVICE, timeout=60)
            self.sys.sleep(8.0)


# ════════════════════════════════════════════════════════════
def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="lpwa.sh", description="ノードを調べる・整える")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor", help="調べるだけ")
    d.add_argument("--no-radio", action="store_true", help="E220 を読まない（サービスを止めない）")
    s = sub.add_parser("setup", help="足りないところだけ直す")
    s.add_argument("number", nargs="?", type=int, help="Pi の番号（pi7 なら 7）")
    s.add_argument("--yes", action="store_true", help="確認を省く")
    s.add_argument("--gnss", dest="gnss", action="store_true", default=None, help="L76K が付いている")
    s.add_argument("--no-gnss", dest="gnss", action="store_false", help="L76K が付いていない")
    s.add_argument("--key-file", help="グループ鍵を読むファイル（setting.ini でもよい）")
    s.add_argument("--change-address", action="store_true", help="番号を変える")
    a = ap.parse_args(argv)
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        print("sudo で実行してください（./lpwa.sh doctor / setup を使えば自動です）")
        return EXIT_ABORT
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _raise_interrupt)
    paths = Paths(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sysm = System()
    try:
        if a.cmd == "doctor":
            return run_doctor(sysm, paths, radio=not a.no_radio)
        if a.number is not None and not 1 <= a.number <= 65534:
            raise Abort("番号は 1〜65534 です")
        name = os.environ.get("SUDO_USER") or None
        owner, home = None, "/root"
        if name and name != "root":
            import pwd
            pw = pwd.getpwnam(name)
            owner, home = (pw.pw_uid, pw.pw_gid), pw.pw_dir
        else:
            name = None
        return Setup(sysm, paths, Options(a.number, a.yes, a.gnss, a.key_file, a.change_address),
                     owner, name, home).run()
    except Abort as e:
        print("\n[中止] {}".format(e))
        return EXIT_ABORT
    except KeyboardInterrupt:
        print("\n[中断] 途中でやめました。もう一度打てば続きから直せます")
        return EXIT_ABORT


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
