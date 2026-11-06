# -*- coding: utf-8 -*-
"""1 対 1 の通信距離テスト（mesh/rangetest.py）と、ゲートウェイからの振り分けのテスト。

偽の無線（2 台をつなぐだけ）と偽の時計で、移動局と固定局の Pi を動かす。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_rangetest.py" -v
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import bleproto as B  # noqa: E402
from mesh import rangetest as R  # noqa: E402
from mesh.gateway import MeshGateway, hello_payload  # noqa: E402
from mesh.store import Store  # noqa: E402

MOBILE, FIXED = 1, 2
BROADCAST_ADDR = 0xFFFF


class _Clock:
    """NodeContext の now / call_later だけを持つ偽の時計。"""

    class _Timer:
        def __init__(self):
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    def __init__(self, address: int):
        self.address = address
        self.t = 0.0
        self.timers: list[tuple[float, "_Clock._Timer", object]] = []

    def now(self) -> float:
        return self.t

    def call_later(self, delay, fn):
        h = self._Timer()
        self.timers.append((self.t + delay, h, fn))
        return h

    def advance(self, sec: float) -> None:
        self.t += sec
        due = [x for x in self.timers if x[0] <= self.t]
        self.timers = [x for x in self.timers if x[0] > self.t]
        for _, h, fn in sorted(due, key=lambda x: x[0]):
            if not h.cancelled:
                fn()


class _Radio:
    """2 台をつなぐ偽の無線。up / down を False にすると、その向きのパケットが消える。"""

    def __init__(self, address: int):
        self.address = address
        self.peer: "_Radio | None" = None
        self.inbox: deque[tuple[bytes, int | None]] = deque()
        self.sent: list[bytes] = []
        self.link_ok = True
        self.rssi = -90
        self._last = None

    def send(self, pkt: bytes) -> None:
        self.sent.append(pkt)
        if self.link_ok and self.peer is not None:
            self.peer.inbox.append((pkt, self.peer.rssi))

    def recv(self, timeout: float):
        if not self.inbox:
            return None
        pkt, self._last = self.inbox.popleft()
        return pkt

    @property
    def last_rssi(self):
        return self._last


class _Pi:
    def __init__(self, address: int):
        self.clock = _Clock(address)
        self.radio = _Radio(address)
        self.tester = R.RangeTester(address)
        self.port = R.RangePort(self.radio, self.tester)
        self.frames: list[B.Frame] = []
        self.tester.attach(self.clock, self.frames.append)
        self.passed: list[bytes] = []       # メッシュに渡ったパケット

    def pump(self) -> None:
        while self.radio.inbox:
            pkt = self.port.recv(0)
            if pkt is not None:
                self.passed.append(pkt)

    def bodies(self, kind: int) -> list[dict]:
        return [json.loads(f.payload) for f in self.frames if f.kind == kind]


class PacketTest(unittest.TestCase):
    def test_ping_roundtrip(self):
        p = R.Ping(1, 2, 7, 123456, R.Pos(26.2124, 127.6809, 5))
        raw = p.encode()
        self.assertEqual(len(raw), R.PING_SIZE)
        self.assertEqual(raw[0], R.RANGE_MAGIC)
        q = R.decode(raw)
        self.assertEqual((q.src, q.dest, q.sid, q.seq), (1, 2, 7, 123456))
        self.assertAlmostEqual(q.pos.lat, 26.2124, places=6)
        self.assertAlmostEqual(q.pos.lon, 127.6809, places=6)
        self.assertEqual(q.pos.acc, 5)

    def test_pong_without_position_or_rssi(self):
        raw = R.Pong(2, 1, 7, 9, None, 3, None).encode()
        self.assertEqual(len(raw), R.PONG_SIZE)
        q = R.decode(raw)
        self.assertIsNone(q.up_rssi)
        self.assertIsNone(q.pos)
        self.assertEqual(q.rx_count, 3)

    def test_unknown_accuracy_and_negative_coords(self):
        q = R.decode(R.Ping(1, 2, 1, 1, R.Pos(-33.8688, -151.2093, None)).encode())
        self.assertIsNone(q.pos.acc)
        self.assertAlmostEqual(q.pos.lon, -151.2093, places=6)

    def test_mesh_packet_is_not_range(self):
        self.assertFalse(R.is_range(b"\x02\x02" + b"\0" * 20))
        self.assertIsNone(R.decode(b"\x52\x01short"))

    def test_ble_payloads(self):
        pos = R.Pos(26.5, 128.0, 12)
        pl = R.ping_payload(9, pos)
        self.assertEqual(pl[0], 9)
        self.assertEqual(R.parse_pos(pl[1:]), R.Pos(26.5, 128.0, 12))
        self.assertIsNone(R.parse_pos(R.pos_payload(None)))
        with self.assertRaises(B.ProtocolError):
            R.parse_pos(b"\0\0")


class PingPongTest(unittest.TestCase):
    def setUp(self):
        self.m, self.f = _Pi(MOBILE), _Pi(FIXED)
        self.m.radio.peer, self.f.radio.peer = self.f.radio, self.m.radio
        self.m.radio.rssi, self.f.radio.rssi = -95, -88

    def _exchange(self, rtt: float = 0.4) -> None:
        self.f.pump()
        self.m.clock.advance(rtt)
        self.m.pump()

    def test_roundtrip_reports_both_rssi_and_positions(self):
        self.f.tester.set_pos(R.Pos(26.0, 127.0, 3))
        self.m.tester.ping(1, 5, FIXED, R.Pos(26.001, 127.0, 4))
        self._exchange()
        res = self.m.bodies(B.KIND_RANGE_RESULT)
        self.assertEqual(len(res), 1)
        r = res[0]
        self.assertTrue(r["ok"])
        self.assertEqual((r["sid"], r["seq"], r["rtt_ms"]), (5, 1, 400))
        self.assertEqual(r["up_rssi"], -88, "固定局が受けた RSSI")
        self.assertEqual(r["down_rssi"], -95, "移動局が受けた RSSI")
        self.assertEqual(r["peer_rx"], 1)
        self.assertEqual(r["peer_pos"], {"lat": 26.0, "lon": 127.0, "acc": 3})
        heard = self.f.bodies(B.KIND_RANGE_HEARD)
        self.assertEqual(len(heard), 1)
        self.assertEqual((heard[0]["src"], heard[0]["seq"], heard[0]["rssi"], heard[0]["rx_count"]),
                         (MOBILE, 1, -88, 1))
        self.assertAlmostEqual(heard[0]["peer_pos"]["lat"], 26.001, places=6)
        self.assertEqual(self.m.passed + self.f.passed, [], "距離テストのパケットはメッシュに渡さない")

    def test_timeout_then_late_pong(self):
        self.m.tester.ping(1, 5, FIXED, None)
        self.f.pump()                       # PONG は出たが、届くのは期限の後
        self.m.clock.advance(R.PING_TIMEOUT + 0.1)
        self.m.pump()
        res = self.m.bodies(B.KIND_RANGE_RESULT)
        self.assertEqual([(r["ok"], r.get("reason"), r.get("late")) for r in res],
                         [(False, "timeout", None), (True, None, True)])

    def test_lost_uplink_times_out_and_counts_only_received(self):
        self.m.radio.link_ok = False
        self.m.tester.ping(1, 5, FIXED, None)
        self._exchange()
        self.m.clock.advance(R.PING_TIMEOUT)
        self.m.radio.link_ok = True
        self.m.tester.ping(2, 5, FIXED, None)
        self._exchange()
        res = self.m.bodies(B.KIND_RANGE_RESULT)
        self.assertEqual([(r["seq"], r["ok"]) for r in res], [(1, False), (2, True)])
        self.assertEqual(res[1]["peer_rx"], 1, "固定局に届いたのは 2 回目だけ")
        self.assertIsNone(res[1]["peer_pos"], "固定局の座標が来ていなければ入れない")

    def test_stale_fixed_position_is_not_sent(self):
        self.f.tester.set_pos(R.Pos(26.0, 127.0, 3))
        self.f.clock.advance(R.POS_MAX_AGE + 1)
        self.m.tester.ping(1, 5, FIXED, None)
        self._exchange()
        self.assertIsNone(self.m.bodies(B.KIND_RANGE_RESULT)[0]["peer_pos"])

    def test_ping_for_someone_else_is_ignored(self):
        self.m.tester.ping(1, 5, 99, None)
        self._exchange()
        self.assertEqual(self.f.radio.sent, [])
        self.assertEqual(self.f.bodies(B.KIND_RANGE_HEARD), [])

    def test_too_fast_ping_is_refused(self):
        self.m.tester.ping(1, 5, FIXED, None)
        self.m.clock.advance(R.MIN_INTERVAL / 2)
        self.m.tester.ping(2, 5, FIXED, None)
        self.assertEqual(len(self.m.radio.sent), 1)
        self.assertIn({"sid": 5, "seq": 2, "sf": 7, "bw": 125, "ok": False, "reason": "busy"},
                      self.m.bodies(B.KIND_RANGE_RESULT))

    def test_airtime_budget_is_enforced(self):
        tester = self.m.tester
        tester.budget = tester._airtime(R.PING_SIZE) * 2.5
        for seq in range(1, 5):
            tester.ping(seq, 5, FIXED, None)
            self.m.clock.advance(R.PING_TIMEOUT + 0.1)
        self.assertEqual(len(self.m.radio.sent), 2)
        reasons = [r.get("reason") for r in self.m.bodies(B.KIND_RANGE_RESULT)]
        self.assertEqual(reasons.count("budget"), 2)
        self.m.clock.advance(3600)           # 1 時間たてば、また送れる
        tester.ping(9, 5, FIXED, None)
        self.assertEqual(len(self.m.radio.sent), 3)

    def test_mesh_packets_pass_through(self):
        self.f.radio.send(b"\x02\x02mesh")
        self.m.pump()
        self.assertEqual(self.m.passed, [b"\x02\x02mesh"])


class _Config:
    """E220Config の代わり。write_ok=False で書き込みに失敗する。"""

    def __init__(self, air=(7, 125), write_ok=True):
        self.air = air
        self.write_ok = write_ok
        self.writes: list[tuple[int, int]] = []

    def read_air(self):
        return self.air if self.write_ok else None

    def write_air(self, sf, bw_khz):
        if not self.write_ok:
            return False
        self.air = (sf, bw_khz)
        self.writes.append((sf, bw_khz))
        return True


class SwitchTest(unittest.TestCase):
    """SF・帯域幅の切り替え。SF と帯域幅がそろっていないパケットは届かない。"""

    def setUp(self):
        self.m, self.f = _Pi(MOBILE), _Pi(FIXED)
        self.m.radio.peer, self.f.radio.peer = self.f.radio, self.m.radio
        self.m.tester.config = _Config()
        self.f.tester.config = _Config()
        self.lost_acks = 0
        for me, other in ((self.m, self.f), (self.f, self.m)):
            self._wire(me, other)

    def _wire(self, me, other):
        def send(pkt, me=me, other=other):
            me.radio.sent.append(pkt)
            if not me.radio.link_ok or me.tester.config.air != other.tester.config.air:
                return
            if isinstance(R.decode(pkt), R.CfgAck) and self.lost_acks > 0:
                self.lost_acks -= 1
                return
            other.radio.inbox.append((pkt, -90))
        me.tester.radio_send = send

    def _run(self, sec, step=0.5):
        for _ in range(int(sec / step)):
            self.m.clock.advance(step)
            self.f.clock.advance(step)
            for _ in range(4):          # 届いたものへの返事まで、その場で回す
                self.f.pump()
                self.m.pump()

    def _states(self, pi):
        return [b["state"] for b in pi.bodies(B.KIND_RANGE_CONFIG_STATE)]

    def test_both_switch_and_confirm(self):
        self.m.tester.request_air(FIXED, 9, 125)
        self.f.pump()
        self.m.pump()
        self._run(10)
        self.assertEqual(self.m.tester.config.air, (9, 125))
        self.assertEqual(self.f.tester.config.air, (9, 125))
        self.assertEqual(self._states(self.m), ["asking", "switching", "confirmed"])
        self.assertEqual(self._states(self.f), ["switching", "confirmed"])
        last = self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]
        self.assertEqual((last["sf"], last["bw"], last["default"]), (9, 125, {"sf": 7, "bw": 125}))
        self.assertEqual(self.f.bodies(B.KIND_RANGE_HEARD), [], "確認の PING は記録に入れない")

    def test_ping_after_switch_reports_new_air(self):
        self.m.tester.request_air(FIXED, 9, 125)
        self._run(10)
        self.m.tester.ping(1, 5, FIXED, None)
        self._run(1)
        r = self.m.bodies(B.KIND_RANGE_RESULT)[-1]
        self.assertTrue(r["ok"])
        self.assertEqual((r["sf"], r["bw"]), (9, 125))
        self.assertEqual(self.f.bodies(B.KIND_RANGE_HEARD)[-1]["sf"], 9)

    def test_no_ack_changes_nothing(self):
        self.m.radio.link_ok = False
        self.m.tester.request_air(FIXED, 9, 125)
        self._run(10)
        self.assertEqual(self.m.tester.config.writes, [])
        self.assertEqual(self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]["reason"], "no_ack")
        self.assertEqual(sum(1 for p in self.m.radio.sent if isinstance(R.decode(p), R.Cfg)), R.CFG_TRIES)
        self.m.radio.link_ok = True
        self.m.tester.ping(1, 5, FIXED, None)
        self._run(1)
        self.assertTrue(self.m.bodies(B.KIND_RANGE_RESULT)[-1]["ok"], "失敗の後も今の設定で通信できる")

    def test_first_ack_lost_is_recovered_by_retry(self):
        self.lost_acks = 1
        self.m.tester.request_air(FIXED, 9, 125)
        self._run(10)
        self.assertEqual(self._states(self.m)[-1], "confirmed")
        self.assertEqual(self._states(self.f)[-1], "confirmed")

    def test_all_acks_lost_peer_reverts(self):
        self.lost_acks = 99
        self.m.tester.request_air(FIXED, 9, 125)
        self._run(R.SWITCH_DELAY + R.REVERT_SEC + 5)
        self.assertEqual(self.m.tester.config.writes, [], "ACK が来なければ自分は変えない")
        self.assertEqual(self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]["reason"], "no_ack")
        self.assertEqual(self.f.tester.config.air, (7, 125), "相手は 30 秒で元に戻す")
        self.assertEqual(self._states(self.f)[-1], "reverted")

    def test_no_link_on_new_air_both_revert(self):
        self.m.tester.request_air(FIXED, 5, 500)
        self.f.pump()
        self.m.pump()
        self._run(R.SWITCH_DELAY + 1)
        self.m.radio.link_ok = False        # 新しい設定では届かない
        self.f.radio.link_ok = False
        self._run(R.REVERT_SEC + 5)
        self.assertEqual(self.m.tester.config.air, (7, 125))
        self.assertEqual(self.f.tester.config.air, (7, 125))
        self.assertEqual(self._states(self.m)[-1], "reverted")
        self.assertEqual(self._states(self.f)[-1], "reverted")
        self.assertEqual(self.m.tester.sf, 7)

    def test_ping_during_switch_is_refused(self):
        self.m.tester.request_air(FIXED, 9, 125)
        self.m.tester.ping(1, 5, FIXED, None)
        self.assertEqual(self.m.bodies(B.KIND_RANGE_RESULT)[-1]["reason"], "switching")

    def test_second_request_during_switch_is_refused(self):
        self.m.tester.request_air(FIXED, 9, 125)
        self.m.tester.request_air(FIXED, 8, 125)
        self.assertEqual(self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]["reason"], "busy")

    def test_invalid_combination_is_refused(self):
        self.m.tester.request_air(FIXED, 11, 125)
        self.assertEqual(self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]["reason"], "invalid")
        self.assertEqual(self.m.radio.sent, [])

    def test_local_change_does_not_touch_peer(self):
        self.m.tester.request_air(MOBILE, 8, 250)
        self.assertEqual(self.m.tester.config.air, (8, 250))
        self.assertEqual(self.f.tester.config.air, (7, 125))
        self.assertEqual(self._states(self.m), ["confirmed"])
        self.assertEqual(self.m.radio.sent, [])

    def test_read_reports_module_value(self):
        self.m.tester.config.air = (9, 250)
        self.m.tester.request_air(BROADCAST_ADDR, 0, 0)
        body = self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]
        self.assertEqual((body["state"], body["sf"], body["bw"]), ("current", 9, 250))
        self.assertEqual(self.m.tester.sf, 9)

    def test_read_failure_when_wiring_is_wrong(self):
        self.m.tester.config.write_ok = False
        self.m.tester.request_air(BROADCAST_ADDR, 0, 0)
        body = self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]
        self.assertEqual((body["state"], body["reason"], body["sf"]), ("failed", "no_response", None))

    def test_write_failure_on_leader(self):
        self.m.tester.config.write_ok = False
        self.m.tester.request_air(FIXED, 9, 125)
        self.f.pump()
        self.m.pump()
        self.assertEqual(self.m.bodies(B.KIND_RANGE_CONFIG_STATE)[-1]["reason"], "no_response")
        self.assertEqual(self.m.tester.sf, 7)

    def test_on_air_callback(self):
        seen = []
        self.m.tester.on_air = lambda sf, bw_hz: seen.append((sf, bw_hz))
        self.m.tester.request_air(MOBILE, 9, 250)
        self.assertEqual(seen, [(9, 250_000)])

    def test_config_through_ble_frame(self):
        self.m.tester.on_ble(B.Frame(B.KIND_RANGE_CONFIG, dest=MOBILE, payload=R.config_payload(8, 500)))
        self.assertEqual(self.m.tester.config.air, (8, 500))
        self.m.tester.on_ble(B.Frame(B.KIND_RANGE_CONFIG, dest=MOBILE, payload=b"\x08"))   # 落ちずに捨てる
        self.assertEqual(self.m.tester.config.air, (8, 500))


class GatewayRangeTest(unittest.TestCase):
    """ゲートウェイが RANGE_PING / RANGE_POS を tester に渡し、INFO に range を入れる。"""

    def setUp(self):
        self.clock = _Clock(MOBILE)
        self.radio = _Radio(MOBILE)
        self.tester = R.RangeTester(MOBILE)
        R.RangePort(self.radio, self.tester)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.frames: list[B.Frame] = []
        self._r = B.Reassembler()
        self.gw = MeshGateway(self.clock, None, self.store, self._on_notify,
                              info={"name": "pi1", "lora": {"sf": 7}}, range_tester=self.tester,
                              wall=lambda: 1000.0)

    def _on_notify(self, chunk: bytes) -> None:
        got = self._r.add(chunk, 0)
        if got:
            self.frames.append(B.Frame.decode(got[1]))

    def _write(self, frame: B.Frame) -> None:
        for c in B.chunk(frame.encode(), 3):
            self.gw.on_ble_write(c)

    def test_info_has_range(self):
        self._write(B.Frame(B.KIND_HELLO, payload=hello_payload(b"x" * 8, 0)))
        info = json.loads([f for f in self.frames if f.kind == B.KIND_INFO][0].payload)
        self.assertEqual(info["range"], 2)
        self.assertEqual(info["lora"], {"sf": 7})

    def test_range_ping_goes_to_radio(self):
        self._write(B.Frame(B.KIND_RANGE_PING, 3, dest=FIXED, payload=R.ping_payload(4, R.Pos(26.0, 127.0, 5))))
        self.assertEqual(len(self.radio.sent), 1)
        p = R.decode(self.radio.sent[0])
        self.assertEqual((p.src, p.dest, p.sid, p.seq), (MOBILE, FIXED, 4, 3))
        self.clock.advance(R.PING_TIMEOUT)
        res = [json.loads(f.payload) for f in self.frames if f.kind == B.KIND_RANGE_RESULT]
        self.assertEqual(res, [{"sid": 4, "seq": 3, "sf": 7, "bw": 125, "ok": False, "reason": "timeout"}])
        self.assertEqual(self.frames[-1].msg_id, 3)

    def test_range_config_goes_to_tester(self):
        self.tester.config = _Config()
        self._write(B.Frame(B.KIND_RANGE_CONFIG, dest=MOBILE, payload=R.config_payload(9, 125)))
        self.assertEqual(self.tester.config.air, (9, 125))
        state = json.loads([f for f in self.frames if f.kind == B.KIND_RANGE_CONFIG_STATE][-1].payload)
        self.assertEqual(state["state"], "confirmed")

    def test_range_pos_and_bad_payload(self):
        self._write(B.Frame(B.KIND_RANGE_POS, payload=R.pos_payload(R.Pos(26.0, 127.0, 2))))
        self.assertEqual(self.tester._pos, R.Pos(26.0, 127.0, 2))
        self._write(B.Frame(B.KIND_RANGE_PING, 1, dest=FIXED, payload=b""))   # 落ちずに捨てる
        self.assertEqual(self.radio.sent, [])


if __name__ == "__main__":
    unittest.main()
