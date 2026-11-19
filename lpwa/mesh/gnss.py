# -*- coding: utf-8 -*-
"""
mesh/gnss.py  ―  ノードの GNSS（L76K）から位置を読む

L76K（Quectel, Waveshare 23721）は UART に NMEA 0183 を流す（既定 9600bps）。ここでは
GGA（測位の有無・衛星数・HDOP・高度・座標）と RMC（有効/無効）だけを読み、
スマホの GPS が使えないときの補いとしてスマホへ渡す（mesh/gateway.py の GNSS）。

    L76K ──UART──▶ GnssReader（専用スレッドで 1 行ずつ読む）──snapshot()──▶ MeshGateway

- 精度: L76K は誤差（m）を直接出さないので、HDOP × UERE_M（5m）で見積もる
- 設置位置: 精度のよい測位が続いたら平均を state/gnss_install.json に残す。屋内に置かれて
  測位できなくなっても、最後に測れた設置位置をスマホに返せるようにする（gnss_plan.md §3.3）
- 時刻: 測位が新しいかどうかは単調時計（monotonic）で判断する。Pi 4 は RTC がなく、
  時計が飛ぶことがあるため。設置位置を残した時刻だけは時計（time.time）で記録する

設定は setting.ini の [GNSS] セクション（なければ GNSS は使わない）:
    port   シリアルポート（例 /dev/ttyAMA5。dtoverlay=uart5 のときの名前は OS 版で変わるので実機で確認）
    baud   ボーレート（既定 9600）
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("mesh.gnss")

UERE_M = 5.0                 # HDOP から誤差を見積もる係数（m）。L76K のデータシートで確認して直す
FRESH_SEC = 30.0             # これより古い測位は「今の位置」として使わない
INSTALL_MAX_ACC_M = 20.0     # 設置位置の平均に入れる測位の精度の上限
INSTALL_MIN_SAMPLES = 30     # これだけ集まったら設置位置を決める（1 秒 1 回なら 30 秒）
INSTALL_WINDOW = 120         # 平均に使う直近の測位の数
INSTALL_SAVE_SEC = 600.0     # 設置位置を書き直す最短の間隔
INSTALL_MOVE_M = 30.0        # これ以上動いたら間隔を待たずに書き直す

KIND_NONE = 0                # 位置なし
KIND_LIVE = 1                # 今の測位
KIND_SAVED = 2               # 保存した設置位置


@dataclass(frozen=True)
class GnssFix:
    lat: float
    lon: float
    acc_m: float | None      # 見積もった誤差（m）
    sats: int | None         # 使っている衛星の数
    alt_m: float | None


@dataclass(frozen=True)
class GnssSnapshot:
    kind: int                # KIND_*
    fix: GnssFix | None
    age_sec: float | None    # 測位（設置位置なら保存）してからの秒数


# ════════════════════════════════════════════════════════════
#  NMEA
# ════════════════════════════════════════════════════════════
def _checksum_ok(line: str) -> bool:
    if "*" not in line:
        return False
    body, _, cs = line[1:].partition("*")
    try:
        want = int(cs[:2], 16)
    except ValueError:
        return False
    got = 0
    for ch in body:
        got ^= ord(ch)
    return got == want


def _coord(value: str, hemi: str, deg_digits: int) -> float | None:
    """ddmm.mmmm（経度は dddmm.mmmm）を度に。"""
    if not value or len(value) < deg_digits + 2 or hemi not in "NSEW" or not hemi:
        return None
    try:
        deg = int(value[:deg_digits])
        minutes = float(value[deg_digits:])
    except ValueError:
        return None
    v = deg + minutes / 60.0
    return -v if hemi in "SW" else v


def _float(s: str) -> float | None:
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _int(s: str) -> int | None:
    try:
        return int(s) if s else None
    except ValueError:
        return None


def parse_nmea(line: str) -> dict | None:
    """GGA / RMC を辞書に。それ以外・チェックサム不一致・壊れた行は None。
    話者 ID（GP / GN / BD / GL など）は区別しない。"""
    line = line.strip()
    if not line.startswith("$") or not _checksum_ok(line):
        return None
    fields = line[1:line.index("*")].split(",")
    tag = fields[0][-3:]
    if tag == "GGA" and len(fields) >= 10:
        return {
            "type": "GGA",
            "lat": _coord(fields[2], fields[3], 2),
            "lon": _coord(fields[4], fields[5], 3),
            "quality": _int(fields[6]) or 0,
            "sats": _int(fields[7]),
            "hdop": _float(fields[8]),
            "alt": _float(fields[9]),
        }
    if tag == "RMC" and len(fields) >= 7:
        return {
            "type": "RMC",
            "valid": fields[2] == "A",
            "lat": _coord(fields[3], fields[4], 2),
            "lon": _coord(fields[5], fields[6], 3),
        }
    return None


def distance_m(a: GnssFix, b: GnssFix) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


# ════════════════════════════════════════════════════════════
#  位置の管理（スレッドから feed_line、ゲートウェイから snapshot）
# ════════════════════════════════════════════════════════════
class GnssState:
    def __init__(self, install_path: str | None = None,
                 mono: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self.install_path = install_path
        self.mono = mono
        self.wall = wall
        self._lock = threading.Lock()
        self._live: GnssFix | None = None
        self._live_at: float | None = None
        self._rmc_valid = True
        self._samples: list[GnssFix] = []
        self._install: GnssFix | None = None
        self._install_at: float | None = None      # wall
        self._install_saved_mono: float | None = None
        self._load_install()

    # ── 入力 ──
    def feed_line(self, line: str) -> None:
        msg = parse_nmea(line)
        if msg is None:
            return
        with self._lock:
            if msg["type"] == "RMC":
                self._rmc_valid = msg["valid"]
                if not msg["valid"]:
                    self._live = None
                return
            # GGA
            if msg["quality"] <= 0 or msg["lat"] is None or msg["lon"] is None or not self._rmc_valid:
                self._live = None
                return
            hdop = msg["hdop"]
            fix = GnssFix(lat=msg["lat"], lon=msg["lon"],
                          acc_m=round(hdop * UERE_M, 1) if hdop is not None else None,
                          sats=msg["sats"], alt_m=msg["alt"])
            self._live = fix
            self._live_at = self.mono()
            self._add_install_sample(fix)

    # ── 出力 ──
    def snapshot(self) -> GnssSnapshot:
        with self._lock:
            now = self.mono()
            if self._live is not None and self._live_at is not None and now - self._live_at <= FRESH_SEC:
                return GnssSnapshot(KIND_LIVE, self._live, now - self._live_at)
            if self._install is not None:
                age = None if self._install_at is None else max(0.0, self.wall() - self._install_at)
                return GnssSnapshot(KIND_SAVED, self._install, age)
            return GnssSnapshot(KIND_NONE, None, None)

    @property
    def install(self) -> GnssFix | None:
        with self._lock:
            return self._install

    # ── 設置位置 ──
    def _add_install_sample(self, fix: GnssFix) -> None:
        if fix.acc_m is None or fix.acc_m > INSTALL_MAX_ACC_M:
            return
        self._samples.append(fix)
        if len(self._samples) > INSTALL_WINDOW:
            del self._samples[0]
        if len(self._samples) < INSTALL_MIN_SAMPLES:
            return
        n = len(self._samples)
        mean = GnssFix(lat=sum(s.lat for s in self._samples) / n,
                       lon=sum(s.lon for s in self._samples) / n,
                       acc_m=round(sum(s.acc_m or 0.0 for s in self._samples) / n, 1),
                       sats=fix.sats, alt_m=fix.alt_m)
        now = self.mono()
        moved = self._install is None or distance_m(self._install, mean) >= INSTALL_MOVE_M
        due = self._install_saved_mono is None or now - self._install_saved_mono >= INSTALL_SAVE_SEC
        if not (moved or due):
            return
        self._install = mean
        self._install_at = self.wall()
        self._install_saved_mono = now
        self._save_install()

    def _load_install(self) -> None:
        if not self.install_path:
            return
        try:
            with open(self.install_path, encoding="utf-8") as f:
                d = json.load(f)
            self._install = GnssFix(lat=float(d["lat"]), lon=float(d["lon"]), acc_m=d.get("acc_m"),
                                    sats=d.get("sats"), alt_m=d.get("alt_m"))
            self._install_at = float(d["saved_at"]) if d.get("saved_at") is not None else None
            log.info("[GNSS] 保存した設置位置 %.6f, %.6f（誤差 約 %s m）",
                     self._install.lat, self._install.lon, self._install.acc_m)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("[GNSS] 設置位置を読めない: %s", e)

    def _save_install(self) -> None:
        if not self.install_path or self._install is None:
            return
        fix = self._install
        data = {"lat": fix.lat, "lon": fix.lon, "acc_m": fix.acc_m, "sats": fix.sats,
                "alt_m": fix.alt_m, "saved_at": self._install_at}
        try:
            os.makedirs(os.path.dirname(self.install_path) or ".", exist_ok=True)
            tmp = self.install_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, self.install_path)
            log.info("[GNSS] 設置位置を保存 %.6f, %.6f（誤差 約 %s m）", fix.lat, fix.lon, fix.acc_m)
        except OSError as e:
            log.error("[GNSS] 設置位置を保存できない: %s", e)


# ════════════════════════════════════════════════════════════
#  シリアルを読むスレッド
# ════════════════════════════════════════════════════════════
class GnssReader:
    """L76K の UART を専用スレッドで読み、GnssState に渡す。ポートが開けない・切れたら
    RETRY_SEC おきに開き直す（モジュールの電源が後から入る場合もあるため）。"""

    RETRY_SEC = 5.0

    def __init__(self, port: str, baud: int, state: GnssState, open_serial=None):
        self.port = port
        self.baud = baud
        self.state = state
        self._open_serial = open_serial
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="gnss", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> GnssSnapshot:
        return self.state.snapshot()

    def _open(self):
        if self._open_serial is not None:
            return self._open_serial(self.port, self.baud)
        import serial  # pyserial（requirements.txt にある）
        return serial.Serial(self.port, self.baud, timeout=1.0)

    def _run(self) -> None:
        warned = False
        while not self._stop.is_set():
            try:
                ser = self._open()
            except Exception as e:  # noqa: BLE001  ポートがない・権限がないなど
                if not warned:
                    log.warning("[GNSS] %s を開けない（%.0f 秒おきに開き直す）: %s", self.port, self.RETRY_SEC, e)
                    warned = True
                self._stop.wait(self.RETRY_SEC)
                continue
            log.info("[GNSS] %s を開いた（%d bps）", self.port, self.baud)
            warned = False
            try:
                while not self._stop.is_set():
                    raw = ser.readline()
                    if raw:
                        self.state.feed_line(raw.decode("ascii", errors="ignore"))
            except Exception as e:  # noqa: BLE001  ケーブルが抜けたなど
                log.warning("[GNSS] 読み取りエラー（開き直す）: %s", e)
            finally:
                try:
                    ser.close()
                except Exception:  # noqa: BLE001
                    pass
            self._stop.wait(self.RETRY_SEC)


def load_gnss_settings(cfg) -> tuple[str, int] | None:
    """setting.ini の [GNSS]。port が空・セクションがなければ None（GNSS を使わない）。"""
    if not cfg.has_section("GNSS"):
        return None
    port = cfg.get("GNSS", "port", fallback="").strip()
    if not port:
        return None
    return port, int(cfg.get("GNSS", "baud", fallback="9600"))
