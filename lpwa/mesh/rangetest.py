# -*- coding: utf-8 -*-
"""
mesh/rangetest.py  ―  1 対 1 の通信距離テスト（ping/pong, メッシュを通さない）

移動局のスマホが RANGE_PING を書くと、Pi は相手の Pi へ PING を直接送る（中継・再送・ACK なし）。
相手の Pi は自分あての PING にすぐ PONG を返し、つながっているスマホへ RANGE_HEARD を知らせる。
PONG が届くか期限が切れたら、移動局のスマホへ RANGE_RESULT を返す。

    スマホ ─BLE─ Pi A ══ PING ══▶ Pi B ─BLE─ スマホ
                      ◀══ PONG ══

LoRa のパケット（先頭 RANGE_MAGIC = 0x52。メッシュの packet.VERSION = 0x02 と重ならないので、
この機能のない Pi はメッシュのパケットとして読めずに捨てる）:
    PING  magic | type=1 | src(2) | dest(2) | sid(1) | seq(4) | lat(i4) | lon(i4) | acc(2)
    PONG  magic | type=2 | src(2) | dest(2) | sid(1) | seq(4) | up_rssi(i1) | rx_count(4)
          | lat(i4) | lon(i4) | acc(2)
    lat / lon は 度 × 1e7。座標なしは NO_COORD、RSSI なしは NO_RSSI、精度なしは NO_ACC。

SF・帯域幅の切り替え（スマホの RANGE_CONFIG）:
    CFG      magic | type=3 | src(2) | dest(2) | cfg_id(1) | sf(1) | bw_khz(2)
    CFG_ACK  magic | type=4 | src(2) | dest(2) | cfg_id(1) | 結果(1)
    A が今の設定で CFG を送る（2 秒おき、最大 3 回）。ACK がなければ何も変えない。
    B は ACK の 3 秒後、A は ACK を受けてすぐ E220 に書き込む（mesh/e220config.py）。
    A は新しい設定で確認の PING（sid=0, seq=0）を 3 秒おきに送る。B は PING が届いたら、
    A は PONG が届いたら確定。30 秒つながらなければ、それぞれ元の設定に戻す。

RangePort が RadioPort を包み、RANGE_MAGIC のパケットだけ RangeTester に渡す（メッシュには渡さない）。
すべてメッシュのスレッド（RealtimeNode のループ）で動かす。
"""
from __future__ import annotations

import json
import logging
import struct
from collections import deque
from dataclasses import dataclass
from typing import Callable

from . import bleproto as B
from . import e220config
from .airtime import lora_airtime
from .core import NodeContext

log = logging.getLogger("mesh.rangetest")

RANGE_MAGIC = 0x52
T_PING = 1
T_PONG = 2
T_CFG = 3
T_CFG_ACK = 4
CFG_OK = 0
CFG_BUSY = 1
CFG_INVALID = 2
NO_COORD = 0x7FFFFFFF
NO_RSSI = -128
NO_ACC = 0xFFFF

_PING = struct.Struct("!BBHHBIiiH")
_PONG = struct.Struct("!BBHHBIbIiiH")
_POS = struct.Struct("!iiH")
_CFG = struct.Struct("!BBHHBBH")
_CFG_ACK = struct.Struct("!BBHHBB")
PING_SIZE = _PING.size      # 21
PONG_SIZE = _PONG.size      # 26

PING_TIMEOUT = 3.0          # PONG を待つ秒数
MIN_INTERVAL = 1.0          # これより短い間隔の ping は断る
POS_MAX_AGE = 60.0          # 固定局のスマホから届いた座標を PONG に入れる期限
BUDGET_RATIO = 0.5          # 送信予算（秒/時）のうち、この機能で使ってよい割合
CFG_RETRY_SEC = 2.0         # CFG の送り直しの間隔
CFG_TRIES = 3
SWITCH_DELAY = 3.0          # 相手の Pi が ACK から書き込むまでの秒数（ACK が消えたときの送り直しに答えるため）
PROBE_SEC = 3.0             # 切り替え後の確認の PING の間隔
REVERT_SEC = 30.0           # これだけつながらなければ元の設定に戻す
_FRAME_OVERHEAD = 7         # lora_e220_b の外層フレーム（magic 2 + ver 1 + len 2 + crc 2）


@dataclass(frozen=True)
class Pos:
    lat: float
    lon: float
    acc: int | None = None

    def to_json(self) -> dict:
        return {"lat": self.lat, "lon": self.lon, "acc": self.acc}


def _enc_pos(pos: Pos | None) -> tuple[int, int, int]:
    if pos is None:
        return NO_COORD, NO_COORD, NO_ACC
    acc = NO_ACC if pos.acc is None else max(0, min(NO_ACC - 1, int(round(pos.acc))))
    return int(round(pos.lat * 1e7)), int(round(pos.lon * 1e7)), acc


def _dec_pos(lat: int, lon: int, acc: int) -> Pos | None:
    if lat == NO_COORD or lon == NO_COORD:
        return None
    return Pos(lat / 1e7, lon / 1e7, None if acc == NO_ACC else acc)


@dataclass(frozen=True)
class Ping:
    src: int
    dest: int
    sid: int
    seq: int
    pos: Pos | None

    def encode(self) -> bytes:
        return _PING.pack(RANGE_MAGIC, T_PING, self.src, self.dest, self.sid, self.seq, *_enc_pos(self.pos))


@dataclass(frozen=True)
class Pong:
    src: int
    dest: int
    sid: int
    seq: int
    up_rssi: int | None
    rx_count: int
    pos: Pos | None

    def encode(self) -> bytes:
        rssi = NO_RSSI if self.up_rssi is None else max(-127, min(127, self.up_rssi))
        return _PONG.pack(RANGE_MAGIC, T_PONG, self.src, self.dest, self.sid, self.seq, rssi,
                          self.rx_count & 0xFFFFFFFF, *_enc_pos(self.pos))


@dataclass(frozen=True)
class Cfg:
    src: int
    dest: int
    cfg_id: int
    sf: int
    bw_khz: int

    def encode(self) -> bytes:
        return _CFG.pack(RANGE_MAGIC, T_CFG, self.src, self.dest, self.cfg_id, self.sf, self.bw_khz)


@dataclass(frozen=True)
class CfgAck:
    src: int
    dest: int
    cfg_id: int
    status: int

    def encode(self) -> bytes:
        return _CFG_ACK.pack(RANGE_MAGIC, T_CFG_ACK, self.src, self.dest, self.cfg_id, self.status)


def is_range(pkt: bytes | None) -> bool:
    return bool(pkt) and pkt[0] == RANGE_MAGIC


def decode(pkt: bytes) -> Ping | Pong | Cfg | CfgAck | None:
    """距離テストのパケットを読む。読めなければ None。"""
    if not is_range(pkt) or len(pkt) < 2:
        return None
    if pkt[1] == T_PING and len(pkt) == PING_SIZE:
        _, _, src, dest, sid, seq, lat, lon, acc = _PING.unpack(pkt)
        return Ping(src, dest, sid, seq, _dec_pos(lat, lon, acc))
    if pkt[1] == T_PONG and len(pkt) == PONG_SIZE:
        _, _, src, dest, sid, seq, rssi, rx, lat, lon, acc = _PONG.unpack(pkt)
        return Pong(src, dest, sid, seq, None if rssi == NO_RSSI else rssi, rx, _dec_pos(lat, lon, acc))
    if pkt[1] == T_CFG and len(pkt) == _CFG.size:
        _, _, src, dest, cfg_id, sf, bw = _CFG.unpack(pkt)
        return Cfg(src, dest, cfg_id, sf, bw)
    if pkt[1] == T_CFG_ACK and len(pkt) == _CFG_ACK.size:
        _, _, src, dest, cfg_id, status = _CFG_ACK.unpack(pkt)
        return CfgAck(src, dest, cfg_id, status)
    return None


def ping_payload(sid: int, pos: Pos | None) -> bytes:
    """RANGE_PING（スマホ → Pi）の payload。テスト・デバッグ用。"""
    return bytes([sid & 0xFF]) + _POS.pack(*_enc_pos(pos))


def pos_payload(pos: Pos | None) -> bytes:
    """RANGE_POS（スマホ → Pi）の payload。テスト・デバッグ用。"""
    return _POS.pack(*_enc_pos(pos))


def config_payload(sf: int, bw_khz: int) -> bytes:
    """RANGE_CONFIG（スマホ → Pi）の payload。テスト・デバッグ用。"""
    return struct.pack("!BH", sf, bw_khz)


def parse_pos(payload: bytes) -> Pos | None:
    if len(payload) < _POS.size:
        raise B.ProtocolError("short position")
    return _dec_pos(*_POS.unpack(payload[:_POS.size]))


class RangePort:
    """RadioPort を包み、距離テストのパケットだけ RangeTester に渡す（メッシュには None を返す）。"""

    def __init__(self, port, tester: "RangeTester"):
        self._port = port
        self.tester = tester
        self.address = getattr(port, "address", None)
        tester.radio_send = port.send

    def send(self, pkt: bytes) -> None:
        self._port.send(pkt)

    def recv(self, timeout: float):
        pkt = self._port.recv(timeout)
        if is_range(pkt):
            self.tester.on_radio(pkt, self._port.last_rssi)
            return None
        return pkt

    @property
    def last_rssi(self):
        return self._port.last_rssi


class RangeTester:
    """距離テストの送り手（移動局）と応答役（固定局）を兼ねる。

    ctx と notify は attach() で後から渡す（RealtimeNode と MeshGateway を作った後）。
    radio_send は RangePort が入れる。
    config は E220Config（mesh/e220config.py）。None なら SF・帯域幅は変えられない。
    on_air は SF・帯域幅が変わったときに呼ぶ（ルーターの送信時間の計算をそろえるため）。
    """

    def __init__(self, address: int, sf: int = 7, bw_hz: int = 125_000, airtime_budget: float = 360.0,
                 timeout: float = PING_TIMEOUT, config=None,
                 on_air: Callable[[int, int], None] | None = None):
        self.address = address
        self.sf = sf
        self.bw_hz = bw_hz
        self.default_air = (sf, bw_hz // 1000)      # setting.ini の値
        self.config = config
        self.on_air = on_air
        self._sw_state: str | None = None           # 切り替えの途中: asking / wait / verify
        self._sw_leader = False                     # True = 操作された側（確認の PING を送る）
        self._sw_peer = 0
        self._sw_id = 0
        self._sw_next_id = 0
        self._sw_new = (0, 0)                       # 切り替え先 (sf, bw_khz)
        self._sw_prev = (0, 0)                      # 元に戻すときの (sf, bw_khz)
        self._sw_tries = 0
        self._sw_timers: list = []
        self.budget = airtime_budget * BUDGET_RATIO
        self.timeout = timeout
        self.ctx: NodeContext | None = None
        self.notify: Callable[[B.Frame], None] | None = None
        self.radio_send: Callable[[bytes], None] | None = None
        self._pending: dict[tuple[int, int, int], tuple[float, object]] = {}   # (dest, sid, seq) → (送信時刻, タイマー)
        self._done: deque[tuple[int, int, int]] = deque(maxlen=64)            # 期限切れ（遅れて届く PONG 用）
        self._last_ping = -1e9
        self._tx_log: deque[tuple[float, float]] = deque()                    # (時刻, 送信時間)
        self._rx_count: dict[tuple[int, int], int] = {}
        self._pos: Pos | None = None
        self._pos_at = -1e9

    def attach(self, ctx: NodeContext, notify: Callable[[B.Frame], None]) -> None:
        self.ctx = ctx
        self.notify = notify

    # ── スマホ → Pi ─────────────────────────────────────────
    def on_ble(self, frame: B.Frame) -> None:
        try:
            if frame.kind == B.KIND_RANGE_PING:
                if not frame.payload:
                    raise B.ProtocolError("empty ping")
                self.ping(frame.msg_id, frame.payload[0], frame.dest, parse_pos(frame.payload[1:]))
            elif frame.kind == B.KIND_RANGE_POS:
                self.set_pos(parse_pos(frame.payload))
            elif frame.kind == B.KIND_RANGE_CONFIG:
                if len(frame.payload) < 3:
                    raise B.ProtocolError("short config")
                sf, bw_khz = struct.unpack("!BH", frame.payload[:3])
                self.request_air(frame.dest, sf, bw_khz)
        except B.ProtocolError as e:
            log.warning("[RANGE] 不正なフレーム: %s", e)

    def set_pos(self, pos: Pos | None) -> None:
        self._pos = pos
        self._pos_at = self.ctx.now()

    def ping(self, seq: int, sid: int, dest: int, pos: Pos | None) -> None:
        now = self.ctx.now()
        if self._sw_state is not None:
            self._result(sid, seq, ok=False, reason="switching")
            return
        if now - self._last_ping < MIN_INTERVAL:
            self._result(sid, seq, ok=False, reason="busy")
            return
        if self._used(now) + self._airtime(PING_SIZE) > self.budget:
            self._result(sid, seq, ok=False, reason="budget")
            return
        self._last_ping = now
        key = (dest, sid, seq)
        self._transmit(Ping(self.address, dest, sid, seq, pos).encode())
        timer = self.ctx.call_later(self.timeout, lambda: self._expire(key))
        self._pending[key] = (now, timer)

    def _expire(self, key: tuple[int, int, int]) -> None:
        if self._pending.pop(key, None) is None:
            return
        self._done.append(key)
        _, sid, seq = key
        self._result(sid, seq, ok=False, reason="timeout")

    # ── 無線 → Pi ───────────────────────────────────────────
    def on_radio(self, pkt: bytes, rssi: int | None) -> None:
        p = decode(pkt)
        if p is None or p.dest != self.address:
            return
        if isinstance(p, Ping):
            self._on_ping(p, rssi)
        elif isinstance(p, Pong):
            self._on_pong(p, rssi)
        elif isinstance(p, Cfg):
            self._on_cfg(p)
        else:
            self._on_cfg_ack(p)

    def _on_ping(self, p: Ping, rssi: int | None) -> None:
        now = self.ctx.now()
        if self._sw_state == "verify" and not self._sw_leader and p.src == self._sw_peer:
            self._sw_confirm()
        probe = p.sid == 0 and p.seq == 0
        n = 0 if probe else self._rx_count.get((p.src, p.sid), 0) + 1
        if not probe:
            self._rx_count[(p.src, p.sid)] = n
        if self._used(now) + self._airtime(PONG_SIZE) <= self.budget:
            pos = self._pos if now - self._pos_at <= POS_MAX_AGE else None
            self._transmit(Pong(self.address, p.src, p.sid, p.seq, rssi, n, pos).encode())
        else:
            log.warning("[RANGE] 送信予算を超えるため PONG を返しません（seq=%d）", p.seq)
        if not probe:
            self._notify(B.KIND_RANGE_HEARD, p.seq, {
                "src": p.src, "sid": p.sid, "seq": p.seq, "rssi": rssi,
                "peer_pos": p.pos.to_json() if p.pos else None, "rx_count": n,
                "sf": self.sf, "bw": self.bw_hz // 1000})

    def _on_pong(self, p: Pong, rssi: int | None) -> None:
        if p.sid == 0 and p.seq == 0:
            if self._sw_state == "verify" and self._sw_leader and p.src == self._sw_peer:
                self._sw_confirm()
            return
        key = (p.src, p.sid, p.seq)
        fields = {"down_rssi": rssi, "up_rssi": p.up_rssi, "peer_rx": p.rx_count,
                  "peer_pos": p.pos.to_json() if p.pos else None}
        got = self._pending.pop(key, None)
        if got is not None:
            sent_at, timer = got
            timer.cancel()
            self._result(p.sid, p.seq, ok=True, rtt_ms=int(round((self.ctx.now() - sent_at) * 1000)), **fields)
        elif key in self._done:
            self._result(p.sid, p.seq, ok=True, late=True, **fields)

    # ── SF・帯域幅の切り替え ────────────────────────────────
    def request_air(self, dest: int, sf: int, bw_khz: int) -> None:
        """スマホの指示。sf=0 は読むだけ、dest が自分なら自分だけ、それ以外は dest と一緒に切り替える。"""
        if sf == 0:
            self._read_air()
        elif self._sw_state is not None:
            self._state("failed", reason="busy")
        elif not e220config.is_valid(sf, bw_khz):
            self._state("failed", reason="invalid")
        elif dest == self.address:
            if self._apply_air(sf, bw_khz):
                self._state("confirmed")
            else:
                self._state("failed", reason="no_response")
        else:
            self._sw_begin("asking", True, dest, self._sw_next_id, (sf, bw_khz))
            self._sw_next_id = (self._sw_next_id + 1) & 0xFF
            self._state("asking")
            self._send_cfg()

    def _read_air(self) -> None:
        if self._sw_state is not None:
            self._state("switching")
            return
        got = self.config.read_air() if self.config is not None else None
        if got is None:
            self._state("failed", reason="no_response", known=False)
            return
        self._set_air(*got)
        self._state("current")

    def _send_cfg(self) -> None:
        if self._sw_state != "asking":
            return
        if self._sw_tries >= CFG_TRIES:
            self._sw_end()
            self._state("failed", reason="no_ack")
            return
        self._sw_tries += 1
        self._transmit(Cfg(self.address, self._sw_peer, self._sw_id, *self._sw_new).encode())
        self._sw_timers.append(self.ctx.call_later(CFG_RETRY_SEC, self._send_cfg))

    def _on_cfg(self, p: Cfg) -> None:
        if self._sw_state == "wait" and p.src == self._sw_peer and p.cfg_id == self._sw_id:
            status = CFG_OK                     # ACK が消えて送り直してきた
        elif self._sw_state is not None:
            status = CFG_BUSY
        elif not e220config.is_valid(p.sf, p.bw_khz):
            status = CFG_INVALID
        else:
            status = CFG_OK
            self._sw_begin("wait", False, p.src, p.cfg_id, (p.sf, p.bw_khz))
            self._sw_timers.append(self.ctx.call_later(SWITCH_DELAY, self._sw_write))
            self._state("switching")
        self._transmit(CfgAck(self.address, p.src, p.cfg_id, status).encode())

    def _on_cfg_ack(self, p: CfgAck) -> None:
        if self._sw_state != "asking" or p.src != self._sw_peer or p.cfg_id != self._sw_id:
            return
        if p.status != CFG_OK:
            self._sw_end()
            self._state("failed", reason="invalid" if p.status == CFG_INVALID else "busy")
            return
        self._sw_cancel_timers()
        self._state("switching")
        self._sw_write()

    def _sw_write(self) -> None:
        """E220 に書き込み、つながるかを確かめ始める。"""
        if not self._apply_air(*self._sw_new):
            self._sw_end()
            self._state("failed", reason="no_response")
            return
        self._sw_state = "verify"
        self._sw_timers.append(self.ctx.call_later(REVERT_SEC, self._sw_revert))
        if self._sw_leader:
            self._send_probe()

    def _send_probe(self) -> None:
        if self._sw_state != "verify":
            return
        self._transmit(Ping(self.address, self._sw_peer, 0, 0, None).encode())
        self._sw_timers.append(self.ctx.call_later(PROBE_SEC, self._send_probe))

    def _sw_confirm(self) -> None:
        self._sw_end()
        self._state("confirmed")

    def _sw_revert(self) -> None:
        prev = self._sw_prev
        self._sw_end()
        if self._apply_air(*prev):
            self._state("reverted", reason="no_link")
        else:
            self._state("failed", reason="no_response")

    def _sw_begin(self, state: str, leader: bool, peer: int, cfg_id: int, new: tuple[int, int]) -> None:
        self._sw_state = state
        self._sw_leader = leader
        self._sw_peer = peer
        self._sw_id = cfg_id
        self._sw_new = new
        self._sw_prev = (self.sf, self.bw_hz // 1000)
        self._sw_tries = 0

    def _sw_end(self) -> None:
        self._sw_cancel_timers()
        self._sw_state = None

    def _sw_cancel_timers(self) -> None:
        for t in self._sw_timers:
            t.cancel()
        self._sw_timers.clear()

    def _apply_air(self, sf: int, bw_khz: int) -> bool:
        if self.config is None or not self.config.write_air(sf, bw_khz):
            return False
        self._set_air(sf, bw_khz)
        return True

    def _set_air(self, sf: int, bw_khz: int) -> None:
        self.sf = sf
        self.bw_hz = bw_khz * 1000
        if self.on_air is not None:
            self.on_air(sf, self.bw_hz)
        log.info("[RANGE] SF=%d 帯域幅=%d kHz", sf, bw_khz)

    def _state(self, state: str, reason: str | None = None, known: bool = True) -> None:
        self._notify(B.KIND_RANGE_CONFIG_STATE, 0, {
            "state": state, "sf": self.sf if known else None, "bw": self.bw_hz // 1000 if known else None,
            "default": {"sf": self.default_air[0], "bw": self.default_air[1]}, "reason": reason})

    # ── 共通 ────────────────────────────────────────────────
    def _airtime(self, size: int) -> float:
        return lora_airtime(size + _FRAME_OVERHEAD, self.sf, self.bw_hz)

    def _used(self, now: float) -> float:
        while self._tx_log and now - self._tx_log[0][0] > 3600.0:
            self._tx_log.popleft()
        return sum(t for _, t in self._tx_log)

    def _transmit(self, pkt: bytes) -> None:
        self._tx_log.append((self.ctx.now(), self._airtime(len(pkt))))
        self.radio_send(pkt)

    def _result(self, sid: int, seq: int, **fields) -> None:
        self._notify(B.KIND_RANGE_RESULT, seq, {"sid": sid, "seq": seq, "sf": self.sf, "bw": self.bw_hz // 1000, **fields})

    def _notify(self, kind: int, msg_id: int, body: dict) -> None:
        if self.notify is not None:
            self.notify(B.Frame(kind, msg_id, src=self.address,
                                payload=json.dumps(body, ensure_ascii=False).encode("utf-8")))
