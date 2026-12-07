# -*- coding: utf-8 -*-
"""
mesh/linkfilter.py  ―  論理的なリンク遮断（受信フィルタ, docs/research/implementation_tasks.md P1-1）

机上に並べたノードでも多段のトポロジと決まった時刻の途絶を作るため、RadioPort を包んで
「トポロジにないリンク」「いま途絶中のリンク」から届いたパケットを受信側で捨てる。
送り手は電波を出すので、送信時間と衝突は本物のまま（シミュレータの cut_mode="filter" と同じ）。
全ノードが同じ遮断表を持ち、それぞれが受信で捨てれば両方向とも切れる。

直前にパケットを送ったノードは v2 パケットのヘッダ（Packet.last_hop）から分かる:
    送信元が出したもの（path は空）         → src
    フラッディングの中継（path に追記）     → path[-1]
    DIRECT の転送・ACK・NACK                → path[hops_taken - 1]（送信元が出した直後は src）
    HOP_ACK（src = 送り手, path は空）      → src
読めないパケット（v1 など）は捨てずに通し、数だけ数える。

使うのは実験用ノード（tools/exp_node.py）だけ。ブリッジ・mesh_node.py には入れない。
"""
from __future__ import annotations

import time
from typing import Callable

from . import packet as P


def packet_sender(raw: bytes) -> int | None:
    """v2 パケットを直前に送ったノード。読めなければ None。"""
    try:
        return P.Packet.decode(raw).last_hop
    except P.PacketError:
        return None


class FilteredPort:
    """RadioPort を包み、遮断したリンクから届いたパケットを捨てる。

    allowed  : 届いてよいリンク（frozenset({a, b}) の集合）。None なら全部
    schedule : is_down(a, b, t0, t1) を持つもの（sim/faults.FaultSchedule）。None なら途絶なし
    clock    : schedule の時刻の基準（実験用ノードでは時計 time.time）
    explog   : 捨てたパケットを rx(dropped=True) で残す（mesh/explog.py）
    """

    def __init__(self, port, me: int, allowed: set[frozenset[int]] | None = None, schedule=None,
                 clock: Callable[[], float] = time.time, explog=None):
        self._port = port
        self.me = me
        self.allowed = allowed
        self.schedule = schedule
        self._clock = clock
        self.explog = explog
        self.address = getattr(port, "address", me)
        self.counters = {"passed": 0, "masked": 0, "outage": 0, "undecodable": 0}

    def send(self, pkt: bytes) -> None:
        self._port.send(pkt)

    def cut_reason(self, sender: int, t: float) -> str | None:
        if self.allowed is not None and frozenset((sender, self.me)) not in self.allowed:
            return "masked"
        if self.schedule is not None and self.schedule.is_down(sender, self.me, t, t):
            return "outage"
        return None

    def recv(self, timeout: float):
        pkt = self._port.recv(timeout)
        if not pkt:
            return pkt
        sender = packet_sender(pkt)
        if sender is None:
            self.counters["undecodable"] += 1
            return pkt
        reason = self.cut_reason(sender, self._clock()) if sender != self.me else None
        if reason is None:
            self.counters["passed"] += 1
            return pkt
        self.counters[reason] += 1
        if self.explog is not None:
            self.explog.rx(pkt, self._port.last_rssi, dropped=True, cut=reason)
        return None     # RealtimeNode は次の poll でまた recv する

    @property
    def last_rssi(self):
        return self._port.last_rssi
