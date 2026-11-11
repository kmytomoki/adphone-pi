# -*- coding: utf-8 -*-
"""
sim/engine.py  ―  離散イベントシミュレータ

各ノードは mesh.core.NodeContext を実装し、その上で Router を動かす。
時刻は仮想時刻なので、数時間分の通信も一瞬で終わる。

送信の流れ（1 ノードは同時に 1 パケットしか送れない）:
    transmit() → 送信キュー → UART 転送 → （キャリアセンス）→ 電波送信
    → 送信終了時に各ノードの受信可否を判定 → UART 転送 → Router.on_receive()

ノードの停止と再起動（sim/faults.py の NodeStop）:
    kill() で止め、revive() で新しい Router を載せて再開する。再起動のたびに世代（gen）を
    進め、止める前に予約したタイマー・送信・受信は、世代が違えば何もしない
    （古い Router のタイマーが新しい Router の横で動いたり、止める前のパケットを
    再起動後に送ったりしないため）。
"""
from __future__ import annotations

import heapq
import itertools
import random
from collections import deque
from typing import Callable

from mesh.core import Delivery, NodeContext, RouterFactory, TxMeta

from .metrics import Metrics
from .radio import Medium, RadioParams, Transmission

_LBT_MAX_TRIES = 10

# 再起動したノードに載せる Router を作る（古い Router から鍵などを引き継ぐため、古い方も渡す）
RestartFactory = Callable[[NodeContext, object], object]


class _Timer:
    __slots__ = ("cancelled",)

    def __init__(self):
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class SimNode:
    """シミュレータ上のノード（NodeContext の実装）。"""

    def __init__(self, sim: "Simulator", address: int, rng: random.Random):
        self.sim = sim
        self.address = address
        self.alive = True
        self.gen = 0               # 再起動のたびに増える
        self.router = None
        self.explog = None         # mesh/explog.py の ExpLog（--event-log のときだけ）
        self._rng = rng
        self._txq: deque[tuple[bytes, TxMeta]] = deque()
        self._busy = False

    # ── NodeContext ─────────────────────────────────────────
    def now(self) -> float:
        return self.sim.now

    def random(self) -> random.Random:
        return self._rng

    def call_later(self, delay: float, fn: Callable[[], None]) -> _Timer:
        gen = self.gen
        return self.sim.schedule(self.sim.now + max(0.0, delay),
                                 lambda: self.alive and self.gen == gen and fn())

    def transmit(self, pkt: bytes, meta: TxMeta) -> None:
        if not self.alive:
            return
        if self.explog is not None:
            self.explog.tx(pkt, meta)      # 実機（RealtimeNode.transmit）と同じ時点で記録する
        self._txq.append((pkt, meta))
        self._kick()

    def deliver(self, delivery: Delivery) -> None:
        if self.explog is not None:
            self.explog.deliver(delivery)
        self.sim.metrics.on_deliver(self.address, delivery, self.sim.now)
        for hook in self.sim.deliver_hooks:
            hook(self.address, delivery)

    # ── 停止・再起動 ────────────────────────────────────────
    def kill(self) -> None:
        self.alive = False
        self._txq.clear()

    def revive(self, router) -> None:
        """新しい Router で再開する（電源を入れ直したのと同じ。RAM の状態は消えている）。"""
        self.gen += 1
        self.alive = True
        self._txq.clear()
        self._busy = False
        self.router = router
        router.start()

    # ── 送受信 ──────────────────────────────────────────────
    def _kick(self) -> None:
        if self._busy or not self._txq:
            return
        self._busy = True
        pkt, meta = self._txq.popleft()
        uart = self.sim.params.uart_time(len(pkt))
        gen = self.gen
        self.sim.schedule(self.sim.now + uart, lambda: self._start_air(pkt, meta, 0, gen))

    def _start_air(self, pkt: bytes, meta: TxMeta, tries: int, gen: int) -> None:
        if gen != self.gen:
            return             # 再起動前に予約した送信
        if not self.alive:
            self._busy = False
            return
        sim = self.sim
        if tries < _LBT_MAX_TRIES and sim.medium.channel_busy(self.address, sim.now):
            sim.metrics.lbt_deferrals += 1
            sim.schedule(sim.now + self._rng.uniform(0.01, 0.1),
                         lambda: self._start_air(pkt, meta, tries + 1, gen))
            return
        air = sim.params.airtime(len(pkt))
        tx = Transmission(self.address, pkt, meta, sim.now, sim.now + air)
        sim.medium.begin(tx)
        sim.metrics.on_tx(self.address, meta, air, sim.now)
        sim.schedule(tx.end, lambda: self._end_air(tx, gen))

    def _end_air(self, tx: Transmission, gen: int) -> None:
        sim = self.sim
        uart = sim.params.uart_time(len(tx.pkt))
        # 電波はもう出ているので、送信の途中で止まったノードのパケットも受信の判定はする
        for r, rssi, reason in sim.medium.receptions(tx, lambda a: sim.nodes[a].alive):
            sim.metrics.on_rx_result(reason)
            if rssi is not None:
                node = sim.nodes[r]
                rgen = node.gen
                sim.schedule(sim.now + uart,
                             lambda node=node, rssi=rssi, rgen=rgen: node._on_air_rx(tx.pkt, rssi, rgen))
        if gen != self.gen:
            return
        self._busy = False
        self._kick()

    def _on_air_rx(self, pkt: bytes, rssi: int, gen: int) -> None:
        if self.alive and self.gen == gen:
            if self.explog is not None:
                self.explog.rx(pkt, rssi)
            self.router.on_receive(pkt, rssi)


class Simulator:
    def __init__(self, positions: dict[int, tuple[float, float]], router_factory: RouterFactory,
                 params: RadioParams | None = None, seed: int = 0,
                 mask: set[frozenset[int]] | None = None, cut_mode: str = "blackout"):
        self.params = params or RadioParams()
        self.now = 0.0
        self.metrics = Metrics()
        self.router_factory = router_factory
        self.retired_routers: list = []    # 再起動で置き換えた Router（集計に使う）
        # Router がアプリ層へメッセージを渡したとき (addr, Delivery) / ノードが再起動した後 (node)
        # に呼ぶ関数（sim/gateway_harness.py が送信箱をつなぐのに使う）
        self.deliver_hooks: list[Callable[[int, Delivery], None]] = []
        self.restart_hooks: list[Callable[[SimNode], None]] = []
        rng = random.Random(seed)
        self.medium = self.make_medium(positions, self.params, rng, mask, cut_mode)
        self._queue: list[tuple[float, int, _Timer, Callable[[], None]]] = []
        self._seq = itertools.count()
        self.nodes = {a: SimNode(self, a, random.Random(rng.getrandbits(32)))
                      for a in sorted(positions)}
        for node in self.nodes.values():
            node.router = router_factory(node)
        for node in self.nodes.values():
            node.router.start()

    @staticmethod
    def make_medium(positions: dict[int, tuple[float, float]], params: RadioParams,
                    rng: random.Random, mask: set[frozenset[int]] | None = None,
                    cut_mode: str = "blackout") -> Medium:
        return Medium(positions, params, random.Random(rng.getrandbits(32)), mask=mask,
                      cut_mode=cut_mode)

    @classmethod
    def preview_medium(cls, positions: dict[int, tuple[float, float]], params: RadioParams,
                       seed: int, mask: set[frozenset[int]] | None = None,
                       cut_mode: str = "blackout") -> Medium:
        """Simulator(seed=seed) が作るのと同じ電波環境（ノードの役割を決める前に使う）。"""
        return cls.make_medium(positions, params, random.Random(seed), mask, cut_mode)

    def schedule(self, at: float, fn: Callable[[], None]) -> _Timer:
        timer = _Timer()
        heapq.heappush(self._queue, (at, next(self._seq), timer, fn))
        return timer

    def run(self, until: float) -> None:
        while self._queue and self._queue[0][0] <= until:
            at, _, timer, fn = heapq.heappop(self._queue)
            if timer.cancelled:
                continue
            self.now = at
            fn()
        self.now = until

    # ── 障害 ────────────────────────────────────────────────
    def apply_faults(self, schedule, restart_factory: RestartFactory | None = None) -> None:
        """sim/faults.py の FaultSchedule を入れる（リンクの途絶と、ノードの停止・再起動）。"""
        if schedule.has_link_faults:
            self.medium.faults = schedule
        for stop in schedule.stops:
            self.stop_node(stop.node, stop.at, stop.down_for, restart_factory)

    def stop_node(self, addr: int, at: float, down_for: float | None = None,
                  restart_factory: RestartFactory | None = None) -> None:
        """ノード addr を時刻 at に止め、down_for 秒後に（指定があれば）新しい Router で再開する。"""
        node = self.nodes[addr]

        def stop():
            if node.alive:
                node.kill()
                self.metrics.on_node_event("stop", addr, self.now)

        def start():
            if node.alive:
                return
            old = node.router
            router = restart_factory(node, old) if restart_factory else self.router_factory(node)
            self.retired_routers.append(old)
            node.revive(router)
            self.metrics.on_node_event("restart", addr, self.now)
            for hook in self.restart_hooks:
                hook(node)      # 世代が進んだ後なので、ここで予約したタイマーは動く

        self.schedule(at, stop)
        if down_for is not None:
            self.schedule(at + down_for, start)

    def hop_distances(self, src: int) -> dict[int, int]:
        """平均 RSSI が感度以上のリンクだけでたどった、src からの最短ホップ数（生存ノードのみ）。"""
        dist = {src: 0}
        frontier = [src]
        while frontier:
            nxt = []
            for a in frontier:
                for b in self.medium.neighbors(a):
                    if b not in dist and self.nodes[b].alive:
                        dist[b] = dist[a] + 1
                        nxt.append(b)
            frontier = nxt
        return dist
