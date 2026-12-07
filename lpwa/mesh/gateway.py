# -*- coding: utf-8 -*-
"""
mesh/gateway.py  ―  スマホ（BLE）とメッシュのあいだの処理（Phase 5）

- BLE から来たチャンクを組み立て、MSG はメッシュへ送り、配送状態（STATUS）を返す
- メッシュから届いたメッセージは受信箱（store.inbox）に保存し、MSG としてスマホへ通知する
- スマホは接続直後に HELLO（client_id と最後に受け取った連番）を送る。Pi は INFO・取りこぼした
  メッセージ・そのスマホが送ったメッセージの最新の配送状態を返す
- 届かなかったメッセージは送信箱に残し、間隔を延ばしながら保持期間まで送り直す（蓄積転送）
- 距離テスト（RANGE_PING / RANGE_POS / RANGE_CONFIG）は range_tester（mesh/rangetest.py）に渡す
- HOP_CONFIG でこの Pi の中継回数の上限（hop_limit）を変え、save_hop に残す（mesh/config.py の overrides.json）
- GNSS（mesh/gnss.py）があれば、ノードの位置を GNSS としてスマホへ送る（HELLO・GNSS_REQ のたびと、変わったとき）
- AIRTIME_REQ に電波の使用量（AIRTIME）を返す。5 分ごとにログにも書く
  （docs/research/node_presence_and_airtime_meter.md §3）
- NODES にはどのパケットでも更新する生存の記録（seen_sec・direct_sec・t_ok）を入れる（同 §2.1 ③・§2.2）

設定で有効にするもの（既定はこれまでと同じ。docs/research/routing_revision_proposals.md）:
- msg_dedup（R2）: 送信箱が本文の先頭に APP_MID_MARK + 4 バイトのメッセージ ID を付け、送り直しでも
  同じ ID を使う。受け取った側は（送信元, ID）で重複を捨てる。受け取る側の処理は設定によらず常に行う
  （付いていなければこれまでどおり）。ID を付けて送るのは全ノードを更新してから
- resend_on_recovery（R1）: 再送待ちのメッセージの宛先（または経路の次のノード）の電波を聞いたら、
  次の送り直しを「今 + 0〜recovery_jitter 秒」に前倒しする（1 通あたり recovery_max 回まで）

すべてメッシュのスレッド（RealtimeNode のループ）で動かす。BLE のコールバックからは
RealtimeNode.post() で渡すこと。スマホへの通知は notify(チャンク) を呼ぶだけで、
BLE への書き出し（とその速さの調整）は呼び出し側（ブリッジ）が行う。

時刻: 送信箱・受信箱に残す時刻は時計（wall, 既定 time.time）で記録する（再起動をまたぐため）。
タイマーの予約だけは ctx（単調時計）を使う。
"""
from __future__ import annotations

import json
import logging
import secrets
import struct
import time
from typing import Callable

from . import bleproto as B
from . import packet as P
from .core import Delivery, NodeContext
from .store import OutboxItem, Store

log = logging.getLogger("mesh.gateway")

_TICK_SEC = 30.0
_PURGE_SEC = 600.0
_GNSS_TICK_SEC = 5.0          # ノードの位置が変わっていないか見る間隔
_GNSS_REFRESH_SEC = 30.0      # 変わっていなくても送り直す間隔（経過秒を新しくするため）
_AIRTIME_LOG_SEC = 300.0      # 電波の使用量をログに書く間隔
_RECOVERY_TICK_SEC = 5.0      # 再送待ちの宛先が聞こえたかを見る間隔（resend_on_recovery）
_NEAR_OK_SEC = 1200.0         # 隣のノードを「生きている」とみなす時間（ANNOUNCE 15 分 ± 10% より長く）
_HOP_QUIET_SEC = 120.0        # R1: 届かなかった時点で経路の次のノードがこの時間聞こえていなければ、
                              # 次のノードが戻ったことも回復の合図にする（聞こえていたなら宛先側の問題）

# R2: 本文の先頭に付けるメッセージ ID の印。0xAE は UTF-8 の先頭に現れない（続きのバイト）ので、
# アプリの本文（UTF-8）や旧アプリの生テキストと取り違えない
APP_MID_MARK = 0xAE
_APP_MID = struct.Struct("!BI")


def wrap_app_mid(app_mid: int, payload: bytes) -> bytes:
    return _APP_MID.pack(APP_MID_MARK, app_mid & 0xFFFFFFFF) + payload


def unwrap_app_mid(payload: bytes) -> tuple[int | None, bytes]:
    """(メッセージ ID, 本文)。ID が付いていなければ (None, そのまま)。"""
    if len(payload) >= _APP_MID.size and payload[0] == APP_MID_MARK:
        return _APP_MID.unpack_from(payload)[1], payload[_APP_MID.size:]
    return None, payload


class MeshGateway:
    def __init__(self, ctx: NodeContext, router, store: Store, notify: Callable[[bytes], None],
                 info: dict | None = None, default_dest: int = B.BROADCAST,
                 retry_base: float = 300.0, retry_max: float = 3600.0, history_limit: int = 50,
                 wall: Callable[[], float] = time.time, range_tester=None,
                 hop_default: int | None = None,
                 save_hop: Callable[[int | None], None] | None = None,
                 gnss=None, msg_dedup: bool = False, resend_on_recovery: bool = False,
                 recovery_jitter: float = 30.0, recovery_max: int = 3):
        self.ctx = ctx
        self.wall = wall
        self.router = router
        self.store = store
        self.notify = notify
        self.info = dict(info or {})
        # 中継回数の上限（HOP_CONFIG）。hop_default は setting.ini の値、save_hop は変更を残す先
        # （None = setting.ini の値に戻した）。save_hop がなければ再起動で setting.ini の値に戻る
        hop_now = getattr(router, "hop_limit", None)
        self.hop_default = hop_now if hop_default is None else hop_default
        self.save_hop = save_hop
        if hop_now is not None:
            # hop_max: アプリが選ばせる上限（古い版の Pi は送らないので、アプリは 7 とみなす）
            self.info.update(hop_cfg=1, hop_limit=hop_now, hop_limit_default=self.hop_default,
                             hop_max=P.MAX_HOP_LIMIT)
        # ノードの GNSS（mesh/gnss.py の GnssReader / GnssState。snapshot() を持つもの）
        self.gnss = gnss
        self._gnss_last_key = None
        self._gnss_last_sent = -1e9
        if gnss is not None:
            self.info["gnss"] = 1
        # 電波の使用量メーター（ルーターが airtime_report を持つときだけ）
        self._has_airtime = callable(getattr(router, "airtime_report", None))
        if self._has_airtime:
            self.info["airtime"] = 1
        self._last_air_log = -1e9
        # R2・R1
        self.msg_dedup = msg_dedup
        self.resend_on_recovery = resend_on_recovery
        self.recovery_jitter = recovery_jitter
        self.recovery_max = recovery_max
        self.info.update(dedup=int(msg_dedup), recovery=int(resend_on_recovery))
        # 送信箱の行 → (最後に届かなかった時刻（ctx.now）, そのとき聞こえていなかった経路の次のノード)
        self._failed_at: dict[int, tuple[float, int | None]] = {}
        self._recovered: dict[int, int] = {}       # 送信箱の行 → 前倒しした回数
        self._started = 0.0
        self.range_tester = range_tester
        if range_tester is not None:
            self.info["range"] = 2
            range_tester.attach(ctx, self._send)
        self.default_dest = default_dest
        self.retry_base = retry_base
        self.retry_max = retry_max
        self.history_limit = history_limit
        self._reasm = B.Reassembler()
        self._clients: dict[int, bytes] = {}       # BLE の stream → client_id
        self._key_wait = False
        self._last_purge = -1e9

    @property
    def addr(self) -> int:
        return self.ctx.address

    def start(self) -> None:
        """前回の続き（Pi の再起動前に送れていなかったもの）を整理して、定期処理を始める。"""
        self.store.recover(self.wall())
        self._started = self.ctx.now()
        self.ctx.call_later(1.0, self._tick)
        if self.gnss is not None:
            self.ctx.call_later(_GNSS_TICK_SEC, self._gnss_tick)
        if self.resend_on_recovery:
            self.ctx.call_later(_RECOVERY_TICK_SEC, self._recovery_tick)

    # ════════════════════════════════════════════════════════
    #  スマホ → Pi
    # ════════════════════════════════════════════════════════
    def on_ble_write(self, data: bytes) -> None:
        if not B.is_chunk(data):
            # 旧アプリ（UTF-8 の生テキスト）: 既定の宛先へ送るだけ。配送状態は返さない
            self._submit(None, 0, self.default_dest, bytes(data))
            return
        try:
            got = self._reasm.add(bytes(data), self.wall())
            if got is None:
                return
            stream, raw = got
            frame = B.Frame.decode(raw)
        except B.ProtocolError as e:
            log.warning("[BLE] 不正なフレーム: %s", e)
            return
        if frame.kind == B.KIND_MSG:
            self._submit(self._clients.get(stream), frame.msg_id, frame.dest, frame.payload)
        elif frame.kind == B.KIND_HELLO:
            self._on_hello(stream, frame)
        elif frame.kind == B.KIND_NODES_REQ:
            self._send_nodes()
        elif frame.kind == B.KIND_HOP_CONFIG:
            self._on_hop_config(frame)
        elif frame.kind == B.KIND_GNSS_REQ:
            self._send_gnss(force=True)
        elif frame.kind == B.KIND_AIRTIME_REQ:
            self._send_airtime()
        elif frame.kind in (B.KIND_RANGE_PING, B.KIND_RANGE_POS, B.KIND_RANGE_CONFIG) and self.range_tester is not None:
            self.range_tester.on_ble(frame)

    def _on_hello(self, stream: int, frame: B.Frame) -> None:
        try:
            client_id, since = B.parse_hello(frame)
        except B.ProtocolError as e:
            log.warning("[BLE] HELLO が不正: %s", e)
            return
        self._clients[stream] = client_id
        last = self.store.last_seq()
        if since > last:
            since = 0           # Pi の受信箱が作り直された（または別の Pi の番号）
        self._send_info()
        self._send_gnss(force=True)
        for item in self.store.inbox_since(since, self.history_limit):
            self._send(B.Frame(B.KIND_MSG, item.seq, item.src, item.dest, item.payload))
        for item in self.store.outbox_for_client(client_id, self.wall() - self.store.hold_sec):
            self._send(B.status_frame(item.app_msg_id, item.state, item.hops))

    def _send_info(self) -> None:
        payload = {**self.info, "addr": self.addr, "last_seq": self.store.last_seq()}
        self._send(B.Frame(B.KIND_INFO, src=self.addr,
                           payload=json.dumps(payload, ensure_ascii=False).encode("utf-8")))

    def _send_gnss(self, force: bool = False) -> None:
        """ノードの位置を送る。force でなければ、位置（種別・座標・精度・衛星数）が変わったときと、
        前回から _GNSS_REFRESH_SEC たったとき（経過秒を新しくするため）だけ送る。"""
        if self.gnss is None:
            return
        try:
            snap = self.gnss.snapshot()
        except Exception as e:  # noqa: BLE001  GNSS の不具合でゲートウェイを止めない
            log.warning("[GNSS] 位置を読めない: %s", e)
            return
        fix = snap.fix
        key = (snap.kind,) + ((round(fix.lat, 6), round(fix.lon, 6), fix.acc_m, fix.sats) if fix else ())
        now = self.ctx.now()
        if not force and key == self._gnss_last_key and now - self._gnss_last_sent < _GNSS_REFRESH_SEC:
            return
        self._gnss_last_key = key
        self._gnss_last_sent = now
        self._send(B.Frame(B.KIND_GNSS, src=self.addr, payload=B.gnss_payload(
            snap.kind, fix.lat if fix else None, fix.lon if fix else None,
            fix.acc_m if fix else None, fix.sats if fix else None, snap.age_sec)))

    def _gnss_tick(self) -> None:
        self._send_gnss()
        self.ctx.call_later(_GNSS_TICK_SEC, self._gnss_tick)

    def _on_hop_config(self, frame: B.Frame) -> None:
        """中継回数の上限を変える。この Pi が送り出すパケット（つながっているスマホのメッセージ・
        ANNOUNCE など）にだけ効く。他の Pi が送ったパケットの中継には関係しない。"""
        if self.hop_default is None:
            log.warning("[BLE] HOP_CONFIG: このゲートウェイには中継回数の設定がない")
            return
        try:
            want = B.parse_hop_config(frame)
        except B.ProtocolError as e:
            log.warning("[BLE] HOP_CONFIG が不正: %s", e)
            return
        value = self.hop_default if want is None else want
        if not 0 <= value <= P.MAX_HOP_LIMIT:
            log.warning("[BLE] hop_limit %d は範囲外（0〜%d）。変えない", value, P.MAX_HOP_LIMIT)
            self._send_info()           # 今の値を返す（アプリの表示を戻すため）
            return
        old = self.router.hop_limit
        self.router.hop_limit = value
        self.info["hop_limit"] = value
        log.info("[BLE] hop_limit %d → %d（setting.ini の値 %d）", old, value, self.hop_default)
        if self.save_hop is not None:
            try:
                self.save_hop(None if value == self.hop_default else value)
            except OSError as e:
                log.error("[BLE] hop_limit を保存できない（再起動で %d に戻る）: %s", self.hop_default, e)
        self._send_info()

    def _send_nodes(self) -> None:
        """ノード一覧。heard_sec はこれまでどおり（鍵を知っているノードの最後の受信）。

        生存の確認（どのパケットでも更新）: seen_sec = 最後に聞いてから何秒、direct_sec = 電波を
        直接聞いてから何秒（隣でなければ null）、t_ok = 「生きている」とみなす秒数。アプリは
        seen_sec ≤ t_ok を「生きている」、≤ 2 × t_ok を「最近聞こえない」、それより長いと「応答なし」と出す。
        鍵をまだ知らない（ANNOUNCE を受けていない）ノードも、電波を聞いていれば name なしで載せる。
        """
        now = self.ctx.now()
        db = self.router.nodedb
        presence = getattr(db, "presence", {})
        interval = getattr(self.router, "announce_interval", None) or 900.0
        far_ok = max(_NEAR_OK_SEC, 2.5 * interval)
        ago = lambda t: int(now - t) if t and now >= t else None  # noqa: E731
        nodes = []
        for a in sorted(set(db.nodes) | set(presence)):
            if a == self.addr:
                continue
            n = db.nodes.get(a)
            p = presence.get(a)
            heard = ago(n.last_heard) if n is not None else None
            seen = ago(p.last_seen) if p is not None else None
            if heard is not None and (seen is None or heard < seen):
                seen = heard
            direct = ago(p.last_direct) if p is not None and p.last_direct is not None else None
            near = direct is not None and direct <= _NEAR_OK_SEC
            nodes.append({"addr": a, "name": n.name if n else "", "role": n.role if n else None,
                          "hops": n.hops_away if n else (1 if near else None),
                          "heard_sec": heard, "seen_sec": seen, "direct_sec": direct,
                          "t_ok": int(_NEAR_OK_SEC if near else far_ok), "known": n is not None})
        self._send(B.Frame(B.KIND_NODES, src=self.addr,
                           payload=json.dumps(nodes, ensure_ascii=False).encode("utf-8")))

    # ── 電波の使用量メーター ────────────────────────────────
    def _airtime_report(self) -> dict | None:
        if not self._has_airtime:
            return None
        try:
            return self.router.airtime_report()
        except Exception as e:  # noqa: BLE001  メーターの不具合でゲートウェイを止めない
            log.warning("[AIRTIME] 使用量を計算できない: %s", e)
            return None

    def _send_airtime(self) -> None:
        rep = self._airtime_report()
        if rep is None:
            return
        self._send(B.Frame(B.KIND_AIRTIME, src=self.addr,
                           payload=json.dumps(rep, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))

    def _log_airtime(self) -> None:
        rep = self._airtime_report()
        if rep is None:
            return
        bd = rep["breakdown"]
        log.info("[AIRTIME] %.1f%%（%.1f 秒 / 仮の上限 %.0f 秒）直近5分 %.1f 秒  受信1分 %.1f 秒  "
                 "内訳 own=%.1f retry=%.1f relay=%.1f ack=%.1f announce=%.1f  捨てた送信 %s",
                 rep["pct"] or 0.0, rep["used"], rep["budget"], rep["last_5m"], rep["rx_1m"],
                 bd["own"], bd["retry"], bd["relay"], bd["ack"], bd["announce"], rep["drops"])

    # ── 送信箱 ──────────────────────────────────────────────
    def _submit(self, client_id: bytes | None, app_msg_id: int, dest: int, payload: bytes) -> None:
        if dest == self.addr:
            return
        app_mid = secrets.randbits(32) if self.msg_dedup else None
        if app_mid is None:
            row_id = self.store.add_outbox(client_id, app_msg_id, dest, payload, self.wall())
        else:
            row_id = self.store.add_outbox(client_id, app_msg_id, dest, payload, self.wall(),
                                           app_mid=app_mid)
        self._send_row(self.store.outbox_get(row_id))

    def _send_row(self, item: OutboxItem) -> None:
        self._key_wait = False
        self._failed_at.pop(item.id, None)
        body = item.payload if item.app_mid is None else wrap_app_mid(item.app_mid, item.payload)
        try:
            key = self.router.send(item.dest, body)
        except (ValueError, P.PacketError) as e:
            log.warning("[MESH] 送れません（%s）: %s", "全体" if item.dest == B.BROADCAST else item.dest, e)
            self._set_state(item, B.ST_FAILED)
            return
        state = B.ST_QUEUED if self._key_wait else B.ST_SENT
        self._set_state(item, state, mesh_msg_id=key.msg_id)
        if item.dest == B.BROADCAST:
            # 同じ Pi につながっている他のスマホにも見せる（受信箱に入れて通知）
            self._store_and_notify(self.addr, B.BROADCAST, key.msg_id, item.payload, item.app_mid)

    def _set_state(self, item: OutboxItem, state: int, **fields) -> None:
        self.store.update_outbox(item.id, self.wall(), state=state, **fields)
        if item.app_msg_id:
            self._send(B.status_frame(item.app_msg_id, state, fields.get("hops", item.hops)))

    # ════════════════════════════════════════════════════════
    #  メッシュ → Pi
    # ════════════════════════════════════════════════════════
    def on_deliver(self, d: Delivery) -> None:
        app_mid, payload = unwrap_app_mid(d.payload)
        self._store_and_notify(d.src, d.dest, d.msg_id, payload, app_mid)

    def _store_and_notify(self, src: int, dest: int, mesh_msg_id: int, payload: bytes,
                          app_mid: int | None = None) -> None:
        if app_mid is None:
            seq = self.store.add_inbox(src, dest, mesh_msg_id, payload, self.wall())
        else:
            seq = self.store.add_inbox(src, dest, mesh_msg_id, payload, self.wall(), app_mid=app_mid)
            if seq is None:
                log.info("[MESH] 0x%04X の同じメッセージ（ID %08X）がまた届いた。スマホへは送らない",
                         src, app_mid)
        if seq is not None:
            self._send(B.Frame(B.KIND_MSG, seq, src, dest, payload))

    def on_event(self, event: str, info: dict) -> None:
        if event == "key_wait":
            self._key_wait = True
            return
        mid = info.get("msg_id")
        item = self.store.outbox_by_mesh_id(mid) if mid is not None else None
        if item is None:
            return
        if event == "key_ready":
            self._set_state(item, B.ST_SENT)
        elif event == "delivered":
            self._set_state(item, B.ST_DELIVERED, hops=info.get("hops"))
        elif event == "broadcast_relayed" and item.state == B.ST_SENT:
            self._set_state(item, B.ST_RELAYED)
        elif event in ("send_failed", "send_expired"):
            delay = min(self.retry_max, self.retry_base * 2 ** item.retries)
            self._set_state(item, B.ST_WAITING, retries=item.retries + 1,
                            next_try_at=self.wall() + delay)
            self._failed_at[item.id] = (self.ctx.now(), self._quiet_next_hop(item.dest))

    # ── R1: 電波の回復を合図に送り直す ──────────────────────
    def _presence(self) -> dict:
        return getattr(self.router.nodedb, "presence", {})

    def _quiet_next_hop(self, dest: int) -> int | None:
        """宛先への経路の次のノードが、いま _HOP_QUIET_SEC 以上聞こえていなければそのアドレス。"""
        route_for = getattr(self.router, "route_for", None)
        route = route_for(dest) if callable(route_for) else None
        if not route:
            return None
        p = self._presence().get(route[0])
        now = self.ctx.now()
        if p is None or p.last_direct is None or now - p.last_direct > _HOP_QUIET_SEC:
            return route[0]
        return None

    def _heard_since(self, dest: int, since: float, quiet_hop: int | None) -> bool:
        """since（ctx.now）より後に、宛先の電波か、届かなかったときに黙っていた次のノードの電波を聞いたか。"""
        presence = self._presence()
        p = presence.get(dest)
        if p is not None and p.last_seen > since:
            return True
        if quiet_hop is not None:
            h = presence.get(quiet_hop)
            if h is not None and h.last_direct is not None and h.last_direct > since:
                return True
        return False

    def _recovery_tick(self) -> None:
        now, wall = self.ctx.now(), self.wall()
        rnd = self.ctx.random()
        for item in self.store.outbox_waiting():
            if self._recovered.get(item.id, 0) >= self.recovery_max:
                continue
            if item.next_try_at is None or item.next_try_at - wall <= self.recovery_jitter:
                continue        # もうすぐ送り直す
            since, quiet_hop = self._failed_at.get(item.id, (self._started, None))
            if not self._heard_since(item.dest, since, quiet_hop):
                continue
            delay = rnd.uniform(0, self.recovery_jitter)
            self._recovered[item.id] = self._recovered.get(item.id, 0) + 1
            self._failed_at[item.id] = (now + delay, None)  # 送り直すまでは同じ理由で前倒ししない
            self.store.update_outbox(item.id, wall, next_try_at=wall + delay)
            log.info("[MESH] 0x%04X が聞こえた → 再送待ちの行 %d を %.0f 秒後に送り直す（%d 回目の前倒し）",
                     item.dest, item.id, delay, self._recovered[item.id])
            self.ctx.call_later(delay, lambda rid=item.id: self._resend_now(rid))
        self.ctx.call_later(_RECOVERY_TICK_SEC, self._recovery_tick)

    def _resend_now(self, row_id: int) -> None:
        item = self.store.outbox_get(row_id)
        if item is not None and item.state == B.ST_WAITING:
            self._send_row(item)

    # ── 定期処理: 送り直し・期限切れ・掃除 ──────────────────
    def _tick(self) -> None:
        now = self.wall()
        for item in self.store.outbox_expired(now):
            self._set_state(item, B.ST_FAILED)
        for item in self.store.outbox_due(now):
            self._send_row(item)
        if now - self._last_purge >= _PURGE_SEC:
            self.store.purge(now)
            self._last_purge = now
            live = {i.id for i in self.store.outbox_waiting()}
            for d in (self._failed_at, self._recovered):
                for k in [k for k in d if k not in live]:
                    del d[k]
        if self._has_airtime and now - self._last_air_log >= _AIRTIME_LOG_SEC:
            self._last_air_log = now
            self._log_airtime()
        self.ctx.call_later(_TICK_SEC, self._tick)

    # ── 通知 ────────────────────────────────────────────────
    def _send(self, frame: B.Frame) -> None:
        for c in B.chunk(frame.encode()):
            self.notify(c)


def hello_payload(client_id: bytes, since: int) -> bytes:
    """テスト・デバッグ用: HELLO の payload を作る。"""
    return client_id[:8].ljust(8, b"\0") + struct.pack("!I", since)
