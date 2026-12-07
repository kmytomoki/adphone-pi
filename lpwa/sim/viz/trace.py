# -*- coding: utf-8 -*-
"""
sim/viz/trace.py  ―  シミュレータの中で起きたことを、画面に送るイベント列として記録する

engine.py・radio.py は変えず、サブクラスで外から見るだけにする。
TracingMedium は乱数を引かないので、同じ seed なら記録しないときと結果は同じ
（tests/test_sim_viz.py で run_scenario の結果が一致することを確かめている）。

イベントは dict で、k が種類:
    send     スマホがメッセージを渡した
    tx       電波の送信が始まった（パケットの中身つき）
    txe      電波の送信が終わった（各ノードの受信の判定と、時間が重なった送信）
    deliver  アプリ層へ渡した
    router   Router の on_event（send_failed など）
    decision Router の判断（中継の取りやめ・再送など。stats の増分）
    resend   送信箱が送り直した
    node     ノードの停止・再起動
    link     リンクの切断・復旧
"""
from __future__ import annotations

import math
import random
import struct

from mesh import packet as P
from mesh.core import MessageKey

from ..engine import Simulator
from ..radio import Medium, RadioParams, Transmission

# 画面に出す Router の判断（RouterStats / ReliableStats のフィールド）
DECISION_STATS = ("relay_cancelled", "duplicates", "retries", "hop_retries", "hop_failures",
                  "links_failed", "nacks_received", "budget_drops", "broadcast_retries",
                  "key_requests", "send_expired")

_TYPE_NAMES = {P.TYPE_ANNOUNCE: "ANNOUNCE", P.TYPE_DATA: "DATA", P.TYPE_GROUP_DATA: "GROUP_DATA",
               P.TYPE_ACK: "ACK", P.TYPE_NACK: "NACK", P.TYPE_HOP_ACK: "HOP_ACK"}
_V1_HEADER = "!HHHBB"


def describe_packet(raw: bytes) -> dict:
    """パケットのバイト列を、画面で見せるヘッダの項目にする。"""
    info = {"raw": raw.hex(), "len": len(raw)}
    try:
        pkt = P.Packet.decode(raw)
    except P.PacketError:
        return {**info, **_describe_v1(raw)}
    flags = [name for bit, name in ((P.FLAG_WANT_ACK, "WANT_ACK"), (P.FLAG_DIRECT, "DIRECT"),
                                    (P.FLAG_FRAGMENT, "FRAGMENT")) if pkt.flags & bit]
    info.update({
        "format": "v2", "type": _TYPE_NAMES.get(pkt.type, hex(pkt.type)), "src": pkt.src, "dest": pkt.dest,
        "msg_id": pkt.msg_id, "hop_limit": pkt.hop_limit, "hop_start": pkt.hop_start,
        "hops_taken": pkt.hops_taken, "flags": flags, "attempt": pkt.attempt,
        "path": [{"addr": a, "q": None if q == P.LINK_Q_UNKNOWN else q}
                 for a, q in zip(pkt.path, pkt.link_q)],
        "header_len": P.HEADER_SIZE + P.PATH_ENTRY * len(pkt.path), "body_len": len(pkt.body),
    })
    return info


def _describe_v1(raw: bytes) -> dict:
    """flood_v1 のヘッダ（src / dest / msg_id / ttl / type）。本文は長さだけ実物に合わせたもの。"""
    size = struct.calcsize(_V1_HEADER)
    if len(raw) < size:
        return {"format": "unknown"}
    src, dest, mid, ttl, ptype = struct.unpack(_V1_HEADER, raw[:size])
    return {"format": "v1", "type": _TYPE_NAMES.get(ptype, hex(ptype)), "src": src, "dest": dest,
            "msg_id": mid, "ttl": ttl, "flags": [], "path": [], "header_len": size,
            "body_len": len(raw) - size}


class TraceLog:
    def __init__(self):
        self.events: list[dict] = []

    def emit(self, event_type: str, t: float, **fields) -> None:
        self.events.append({"seq": len(self.events), "k": event_type, "t": t, **fields})

    def since(self, cursor: int) -> list[dict]:
        return self.events[cursor:]

    def __len__(self) -> int:
        return len(self.events)


class TracingMedium(Medium):
    """送信の始まりと受信の判定を記録する Medium。判定そのものは Medium に任せる。"""

    def __init__(self, positions, params, rng, mask=None, faults=None, cut_mode="blackout",
                 trace: TraceLog | None = None):
        super().__init__(positions, params, rng, mask=mask, faults=faults, cut_mode=cut_mode)
        self.trace = trace if trace is not None else TraceLog()
        self.exp_of = lambda key: None     # MessageKey → 実験 ID（Metrics を知っている側が入れる）
        self._next_id = 0

    def begin(self, tx: Transmission) -> None:
        super().begin(tx)
        tid = tx.trace_id = self._next_id
        self._next_id += 1
        meta = tx.meta
        key = meta.key
        self.trace.emit("tx", tx.start, id=tid, node=tx.sender, end=tx.end, kind=meta.kind,
                        key=[key.src, key.msg_id] if key else None, exp=self.exp_of(key),
                        air=tx.end - tx.start, uart=self.params.uart_time(len(tx.pkt)),
                        pkt=describe_packet(tx.pkt))

    def receptions(self, tx: Transmission, is_alive) -> list[tuple[int, int | None, str]]:
        overlap = [t.trace_id for t in self._recent
                   if t is not tx and t.start < tx.end and t.end > tx.start]
        results = super().receptions(tx, is_alive)
        self.trace.emit("txe", tx.end, id=tx.trace_id, node=tx.sender, overlap=overlap,
                        rx=[{"n": r, "rssi": rssi, "why": why} for r, rssi, why in results])
        return results

    def move(self, addr: int, x: float, y: float) -> None:
        """ノードを動かす。リンクごとのシャドウイングはそのままにして、距離の分だけ RSSI を変える。"""
        p = self.params
        old = self.positions[addr]
        for b, pos in self.positions.items():
            if b == addr:
                continue
            shadow = (p.tx_power_dbm - p.path_loss(math.hypot(old[0] - pos[0], old[1] - pos[1]))
                      - self._mean[(addr, b)])
            rssi = p.tx_power_dbm - p.path_loss(math.hypot(x - pos[0], y - pos[1])) - shadow
            self._mean[(addr, b)] = self._mean[(b, addr)] = rssi
        self.positions[addr] = (x, y)


class TracingSimulator(Simulator):
    """イベントを記録する Simulator。ノードの動きは Simulator と同じ。"""

    def __init__(self, positions, router_factory, params: RadioParams | None = None, seed: int = 0,
                 mask=None, cut_mode: str = "blackout", trace: TraceLog | None = None):
        self.trace = trace if trace is not None else TraceLog()
        self._stat_seen: dict[tuple[int, int, str], int] = {}
        super().__init__(positions, router_factory, params, seed=seed, mask=mask, cut_mode=cut_mode)
        self.medium.exp_of = self._exp_of
        self.deliver_hooks.append(self._on_deliver)

    def make_medium(self, positions, params, rng, mask=None, cut_mode="blackout"):
        return TracingMedium(positions, params, random.Random(rng.getrandbits(32)), mask=mask,
                             cut_mode=cut_mode, trace=self.trace)

    @classmethod
    def preview_medium(cls, positions, params, seed, mask=None, cut_mode="blackout"):
        return Simulator.preview_medium(positions, params, seed, mask, cut_mode)

    def schedule(self, at, fn):
        def run_and_tap():
            fn()
            self._tap_stats()
        return super().schedule(at, run_and_tap)

    def run_to_next_event(self, limit: float) -> None:
        """次にイベントが記録されるまで進める（なければ limit まで）。"""
        before = len(self.trace)
        while len(self.trace) == before and self._queue and self._queue[0][0] <= limit:
            self.run(self._queue[0][0])
        if len(self.trace) == before:
            self.run(limit)

    def _exp_of(self, key: MessageKey | None):
        rec = self.metrics._lookup(key)
        return list(rec.exp_id) if rec is not None and rec.exp_id else None

    def _on_deliver(self, addr, delivery) -> None:
        from ..metrics import parse_exp_id
        exp = parse_exp_id(delivery.payload)
        self.trace.emit("deliver", self.now, node=addr, src=delivery.src, dest=delivery.dest,
                        msg_id=delivery.msg_id, hops=delivery.hops, exp=list(exp) if exp else None)

    def _tap_stats(self) -> None:
        """Router の stats が増えていたら、その判断をイベントにする。"""
        for addr, node in self.nodes.items():
            stats = getattr(node.router, "stats", None)
            if stats is None:
                continue
            for name in DECISION_STATS:
                value = getattr(stats, name, 0)
                seen_key = (addr, node.gen, name)
                seen = self._stat_seen.get(seen_key, 0)
                if value > seen:
                    self._stat_seen[seen_key] = value
                    self.trace.emit("decision", self.now, node=addr, stat=name, n=value - seen)
