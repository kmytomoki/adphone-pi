# -*- coding: utf-8 -*-
"""論理的なリンク遮断（mesh/linkfilter.py, P1-1）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_linkfilter.py" -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import packet as P  # noqa: E402
from mesh.explog import ExpLog  # noqa: E402
from mesh.linkfilter import FilteredPort, packet_sender  # noqa: E402
from sim.faults import FaultSchedule  # noqa: E402


class PacketSenderTest(unittest.TestCase):
    """直前にパケットを送ったノードが、どの種類でも正しく分かる。"""

    def test_origin_and_flood_relays(self):
        p = P.Packet(P.TYPE_DATA, 5, 9, 1, 3, 3, b"x" * 20)
        self.assertEqual(packet_sender(p.encode()), 5)
        r1 = p.relayed_by(7)
        self.assertEqual(packet_sender(r1.encode()), 7)
        self.assertEqual(packet_sender(r1.relayed_by(8).encode()), 8)
        ann = P.Packet(P.TYPE_ANNOUNCE, 4, P.BROADCAST_ADDR, 2, 3, 3, b"a" * 40)
        self.assertEqual(packet_sender(ann.relayed_by(6).encode()), 6)

    def test_direct_hops(self):
        # 1 → 2 → 3 → 4 を DIRECT で
        p = P.Packet(P.TYPE_DATA, 1, 4, 1, 2, 2, b"x" * 20, flags=P.FLAG_DIRECT, path=(2, 3))
        self.assertEqual(packet_sender(p.encode()), 1)
        f1 = p.forwarded()
        self.assertEqual(packet_sender(f1.encode()), 2)
        self.assertEqual(packet_sender(f1.forwarded().encode()), 3)
        # ACK は逆向きに 4 → 3 → 2 → 1
        ack = P.Packet(P.TYPE_ACK, 4, 1, 9, 2, 2, b"k" * 20, flags=P.FLAG_DIRECT, path=(3, 2))
        self.assertEqual(packet_sender(ack.encode()), 4)
        self.assertEqual(packet_sender(ack.forwarded().encode()), 3)
        self.assertEqual(packet_sender(ack.forwarded().forwarded().encode()), 2)

    def test_hop_ack_and_retry(self):
        hack = P.Packet(P.TYPE_HOP_ACK, 3, 2, 7, 0, 0, b"h" * 8, flags=P.FLAG_DIRECT)
        self.assertEqual(packet_sender(hack.encode()), 3)
        retry = P.Packet(P.TYPE_DATA, 1, 4, 1, 2, 2, b"x" * 20, flags=P.FLAG_DIRECT,
                         path=(2, 3)).forwarded().with_attempt(1)
        self.assertEqual(packet_sender(retry.encode()), 2)

    def test_unreadable(self):
        self.assertIsNone(packet_sender(b"\x00\x01garbage"))
        self.assertIsNone(packet_sender(b""))


class _Queue:
    def __init__(self):
        self.q = deque()

    def recv(self, timeout):
        return self.q.popleft() if self.q else None

    def send(self, pkt):
        pass

    @property
    def last_rssi(self):
        return -110


def _from(sender: int, mid: int = 1) -> bytes:
    """sender が送ったように見える v2 パケット（送信元 9 のデータを sender が中継した）。"""
    return P.Packet(P.TYPE_DATA, 9, P.BROADCAST_ADDR, mid, 3, 3, b"x" * 20).relayed_by(sender).encode()


class FilteredPortTest(unittest.TestCase):
    def setUp(self):
        self.q = _Queue()
        self.t = [100.0]

    def _port(self, **kw):
        return FilteredPort(self.q, 2, clock=lambda: self.t[0], **kw)

    def test_mask(self):
        port = self._port(allowed={frozenset((1, 2)), frozenset((2, 3))})
        self.q.q.extend([_from(1), _from(4), _from(3)])
        self.assertIsNotNone(port.recv(0))
        self.assertIsNone(port.recv(0))          # 4–2 はトポロジにない
        self.assertIsNotNone(port.recv(0))
        self.assertEqual(port.counters, {"passed": 2, "masked": 1, "outage": 0, "undecodable": 0})

    def test_outage_window(self):
        s = FaultSchedule()
        s.add_down(2, 3, 150.0, 200.0)
        s.finalize()
        port = self._port(schedule=s)
        for t, ok in [(149.0, True), (150.5, False), (199.0, False), (201.0, True)]:
            self.t[0] = t
            self.q.q.append(_from(3, mid=int(t)))
            self.assertEqual(port.recv(0) is not None, ok, t)
        self.q.q.append(_from(1))
        self.t[0] = 160.0
        self.assertIsNotNone(port.recv(0))       # 1–2 は切れていない
        self.assertEqual(port.counters["outage"], 2)

    def test_unreadable_passes(self):
        port = self._port(allowed=set())
        self.q.q.append(b"\x01legacy-v1-packet")
        self.assertEqual(port.recv(0), b"\x01legacy-v1-packet")
        self.assertEqual(port.counters["undecodable"], 1)

    def test_dropped_is_logged_but_not_seen(self):
        with tempfile.TemporaryDirectory() as d:
            lg = ExpLog(os.path.join(d, "2.jsonl"), 2, "f")
            s = FaultSchedule()
            s.add_down(2, 3, 150.0, 200.0)
            s.finalize()
            port = self._port(schedule=s, explog=lg)
            pkt = _from(3)
            self.t[0] = 160.0
            self.q.q.append(pkt)
            self.assertIsNone(port.recv(0))
            lg.rx(pkt, -100)                     # 途絶が終わってから同じパケットが届いた
            lg.close()
            with open(lg.path, encoding="utf-8") as f:
                rx = [json.loads(l) for l in f if '"rx"' in l]
        self.assertEqual([(r["dropped"], r.get("cut"), r["first_seen"]) for r in rx],
                         [(True, "outage", True), (False, None, True)])


if __name__ == "__main__":
    unittest.main()
