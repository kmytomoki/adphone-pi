# -*- coding: utf-8 -*-
"""
sim/gateway_harness.py  ―  シミュレータの各ノードに送信箱（MeshGateway + Store）を載せる

実機のブリッジ（ble_final_version/adphone_ble_lpwa_bridge.py）と同じつなぎ方にする:
    - メッセージは BLE v2 の MSG フレームとして MeshGateway.on_ble_write() に渡す（スマホが書き込むのと同じ）
    - Router の on_event → MeshGateway.on_event（配送状態・送り直しの予約）
    - Router がアプリ層へ渡したメッセージ → MeshGateway.on_deliver（受信箱）
MeshGateway・Store・Router のコードは変えない。時計（wall）に仮想時刻を、ctx に SimNode を渡すだけ。

mode:
    "noretry" : 送信箱を通すが送り直さない（送り直しの間隔を事実上無限にする）。H2 の M3
    "on"      : 送信箱あり（既定 5 分 → 10 分 → …、上限 1 時間、24 時間保持）。H2 の M4

Store はノードの再起動をまたいで残す（実機では SQLite のファイル）。再起動のあとは MeshGateway を
作り直して start() する（Store.recover() が ACK 待ちだったものを送り直しに回す）。

送信箱は送り直すたびに router.send() を呼ぶので、メッシュの msg_id が変わる。_RouterTap が
send() を横で見て、本文の実験 ID で同じメッセージに結びつける（Metrics.on_resend）。
"""
from __future__ import annotations

import logging

from mesh import bleproto as B
from mesh.core import Delivery, MessageKey
from mesh.explog import LoggingStore
from mesh.gateway import MeshGateway
from mesh.store import Store

from .metrics import EXP_ID_LEN, MessageRecord, parse_exp_id

MODES = ("noretry", "on")

# 送り直さないときの間隔（秒）。next_try_at がシミュレーションの時間内に来ない値
_NEVER = 1e15

# スマホ側の BLE の stream（Pi → スマホは bleproto.PI_STREAM）
_APP_STREAM = 1

_STATE_NAMES = {B.ST_QUEUED: "queued", B.ST_SENT: "sent", B.ST_RELAYED: "relayed",
                B.ST_DELIVERED: "delivered", B.ST_WAITING: "waiting", B.ST_FAILED: "failed"}


class _RouterTap:
    """MeshGateway に渡す Router の代わり。send() を記録し、ほかの属性は本物の Router を見せる。"""

    def __init__(self, harness: "GatewayHarness", router):
        self._harness = harness
        self._router = router

    def send(self, dest: int, payload: bytes) -> MessageKey:
        key = self._router.send(dest, payload)
        self._harness._on_router_send(key, dest, payload)
        return key

    def __getattr__(self, name):
        return getattr(self._router, name)


class GatewayHarness:
    def __init__(self, sim, mode: str = "on", retry_base: float = 300.0, retry_max: float = 3600.0,
                 hold_sec: float = 24 * 3600):
        if mode not in MODES:
            raise ValueError("mode は {} のいずれか（現在 {}）".format("/".join(MODES), mode))
        self.sim = sim
        self.mode = mode
        self.retry_base = retry_base if mode == "on" else _NEVER
        self.retry_max = retry_max if mode == "on" else _NEVER
        self.hold_sec = hold_sec
        self.stores: dict[int, Store] = {}
        self.gateways: dict[int, MeshGateway] = {}
        self._app_ids: dict[int, int] = {}
        self._pending: dict[tuple[int, int, int], MessageRecord] = {}   # 送信箱に渡したが未送信
        self._sent_exp: set[tuple[int, int, int]] = set()
        self._failed_seq = 0
        # 送れない宛先が続くと送信箱が警告を出し続けるので、シミュレーション中は抑える
        logging.getLogger("mesh.gateway").setLevel(logging.ERROR)
        sim.deliver_hooks.append(self._on_deliver)
        sim.restart_hooks.append(self.attach)

    # ── 組み立て ────────────────────────────────────────────
    def attach_all(self) -> None:
        for node in self.sim.nodes.values():
            self.attach(node)

    def attach(self, node) -> None:
        """node に MeshGateway を載せて start() する（起動時と、再起動の後）。"""
        addr = node.address
        store = self.stores.get(addr)
        if store is None:
            explog = getattr(node, "explog", None)     # --event-log のときは送信箱の変化も記録する
            store = (LoggingStore(explog, ":memory:", hold_sec=self.hold_sec) if explog is not None
                     else Store(":memory:", hold_sec=self.hold_sec))
            self.stores[addr] = store
        gw = MeshGateway(node, _RouterTap(self, node.router), store, notify=lambda chunk: None,
                         retry_base=self.retry_base, retry_max=self.retry_max,
                         wall=lambda: self.sim.now)
        self.gateways[addr] = gw
        gw.start()

    def forward_event(self, addr: int, event: str, info: dict) -> None:
        """Router の on_event を、そのノードの送信箱へ渡す。"""
        gw = self.gateways.get(addr)
        if gw is not None:
            gw.on_event(event, info)

    # ── スマホ → 送信箱 ─────────────────────────────────────
    def submit(self, src: int, dest: int, payload: bytes, record: MessageRecord) -> None:
        """スマホが src の Pi へメッセージを書き込んだのと同じ。record は集計に使う。"""
        gw = self.gateways[src]
        exp = record.exp_id
        if exp is None:
            raise ValueError("送信箱を通すメッセージには実験 ID が要る（本文 {} バイト以上）".format(EXP_ID_LEN))
        self._pending[exp] = record
        app_id = self._app_ids[src] = self._app_ids.get(src, 0) + 1
        frame = B.Frame(B.KIND_MSG, msg_id=app_id, dest=dest, payload=payload)
        for c in B.chunk(frame.encode(), stream=_APP_STREAM):
            gw.on_ble_write(c)
        if exp in self._pending:
            # 送信箱が送れなかった（Router が例外を出した）。到達率の分母には入れる
            self._failed_seq += 1
            self.sim.metrics.on_origin(MessageKey(src, (1 << 32) + self._failed_seq),
                                       self._pending.pop(exp))
            explog = self.sim.nodes[src].explog
            if explog is not None:
                explog.submit(exp, dest, None)

    def _on_router_send(self, key: MessageKey, dest: int, payload: bytes) -> None:
        exp = parse_exp_id(payload)
        if exp is None:
            return
        record = self._pending.pop(exp, None)
        resend = record is None and exp in self._sent_exp
        if record is not None:
            self._sent_exp.add(exp)
            self.sim.metrics.on_origin(key, record)
        elif resend:
            self.sim.metrics.on_resend(key, exp, self.sim.now)
        explog = self.sim.nodes[key.src].explog       # 実機の実験用ノードと同じ submit を残す
        if explog is not None and (record is not None or resend):
            explog.submit(exp, dest, key, resend=resend)

    # ── メッシュ → 受信箱 ───────────────────────────────────
    def _on_deliver(self, addr: int, delivery: Delivery) -> None:
        gw = self.gateways.get(addr)
        if gw is not None:
            gw.on_deliver(delivery)

    def inbox_count(self, addr: int) -> int:
        return self.stores[addr].last_seq()

    # ── 終わりの集計 ─────────────────────────────────────────
    def finalize(self) -> dict:
        """試行の終わりに、ユニキャストの送信箱の状態の内訳を Metrics に入れる。

        Returns: {"inbox_unicast_rows": 宛先の受信箱に入ったユニキャストの件数}
        （Router がアプリ層へ渡した回数と一致するはず。受信箱の重複排除のキーは Router と同じ）
        """
        inbox = 0
        for addr, store in self.stores.items():
            rows = store.db.execute("SELECT state, COUNT(*) FROM outbox WHERE dest != ? GROUP BY state",
                                    (B.BROADCAST,)).fetchall()
            for state, n in rows:
                self.sim.metrics.outbox_final[_STATE_NAMES.get(state, str(state))] += n
            inbox += store.db.execute("SELECT COUNT(*) FROM inbox WHERE dest = ?", (addr,)).fetchone()[0]
        return {"inbox_unicast_rows": inbox}
