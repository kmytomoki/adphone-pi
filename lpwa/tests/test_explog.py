# -*- coding: utf-8 -*-
"""実験用の構造化ログ（mesh/explog.py, P0-3）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_explog.py" -v
"""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import time
import unittest
from collections import Counter, deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import bleproto as B  # noqa: E402
from mesh import packet as P  # noqa: E402
from mesh.core import Delivery, MessageKey, TxMeta  # noqa: E402
from mesh.explog import ENV_DIR, ENV_RUN, ExpLog, LoggingStore, exp_payload, redact_setting  # noqa: E402
from mesh.identity import AnnounceInfo, Identity  # noqa: E402
from mesh.nodedb import NodeDB  # noqa: E402
from mesh.realtime import RealtimeNode  # noqa: E402
from mesh.reliable import ReliableRouter  # noqa: E402
from sim.faults import LinkOutage  # noqa: E402
from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402

_SECRET = "避難所Bで要救助者3名"


def _read(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


class _Hub:
    def __init__(self):
        self.ports = []


class _Port:
    def __init__(self, hub, address):
        self.hub, self.address = hub, address
        self.inbox = deque()
        hub.ports.append(self)

    def send(self, pkt):
        for p in self.hub.ports:
            if p is not self:
                p.inbox.append(pkt)

    def recv(self, timeout):
        return self.inbox.popleft() if self.inbox else None

    @property
    def last_rssi(self):
        return -95


class FromEnvTest(unittest.TestCase):
    def test_disabled_without_env(self):
        self.assertIsNone(ExpLog.from_env(1, env={}))

    def test_path_from_env(self):
        with tempfile.TemporaryDirectory() as d:
            lg = ExpLog.from_env(5, env={ENV_DIR: d, ENV_RUN: "E1-r01"})
            self.assertEqual(lg.path, os.path.join(d, "E1-r01", "5.jsonl"))
            lg.close()
            lines = _read(lg.path)
            self.assertEqual([l["event"] for l in lines], ["header", "run_start", "run_end"])
            self.assertEqual(lines[0]["run_id"], "E1-r01")

    def test_redact_group_key(self):
        text = "[E220-900JP]\nown_address=1\ngroup_key_hex=00112233aabb\n"
        out = redact_setting(text)
        self.assertNotIn("00112233aabb", out)
        self.assertIn("own_address=1", out)


class RealtimeTwoNodeTest(unittest.TestCase):
    """偽の無線の上で 2 台の RealtimeNode（routed_v2）を動かし、両方のログを確かめる。"""

    def test_unicast_is_logged_on_both_sides(self):
        with tempfile.TemporaryDirectory() as d:
            clock = [0.0]
            now = lambda: clock[0]  # noqa: E731
            ia, ib = Identity.generate(), Identity.generate()
            dba, dbb = NodeDB(), NodeDB()
            dba.learn(2, AnnounceInfo(ib.ed_pub, ib.dh_pub, "CLIENT", ""), 0.0)
            dbb.learn(1, AnnounceInfo(ia.ed_pub, ia.dh_pub, "CLIENT", ""), 0.0)
            la = ExpLog(os.path.join(d, "r", "1.jsonl"), 1, "r", wall=now, mono=now)
            lb = ExpLog(os.path.join(d, "r", "2.jsonl"), 2, "r", wall=now, mono=now)
            got = []
            hub = _Hub()
            a = RealtimeNode(_Port(hub, 1), lambda ctx: ReliableRouter(
                ctx, identity=ia, nodedb=dba, announce_interval=None, on_event=la.wrap_event(None)),
                clock=now, rng=random.Random(1), explog=la)
            b = RealtimeNode(_Port(hub, 2), lambda ctx: ReliableRouter(
                ctx, identity=ib, nodedb=dbb, announce_interval=None, on_event=lb.wrap_event(None)),
                on_deliver=got.append, clock=now, rng=random.Random(2), explog=lb)
            la.attach(a)
            lb.attach(b)
            payload = exp_payload(3, 1, 7, bytes(10) + _SECRET.encode("utf-8"))
            key = a.router.send(2, payload)
            la.submit((3, 1, 7), 2, key)
            for _ in range(2000):
                clock[0] += 0.05
                b.poll(0)
                a.poll(0)
                if got and a.router.stats.acked:
                    break
            self.assertEqual(len(got), 1)
            la.close()
            lb.close()

            ea, eb = _read(la.path), _read(lb.path)
            for lines in (ea, eb):
                self.assertEqual(lines[0]["event"], "header")
                self.assertEqual([l["seq"] for l in lines], list(range(len(lines))))
            tx = [l for l in ea if l["event"] == "tx" and l["kind"] == "origin"]
            self.assertEqual(len(tx), 1)
            self.assertEqual((tx[0]["src"], tx[0]["dest"], tx[0]["msg_id"]), (1, 2, key.msg_id))
            self.assertGreater(tx[0]["airtime_est"], 0)
            rx = [l for l in eb if l["event"] == "rx" and l["type"] == P.TYPE_DATA]
            self.assertTrue(rx and rx[0]["rssi"] == -95 and rx[0]["first_seen"])
            deliver = [l for l in eb if l["event"] == "deliver"]
            self.assertEqual(deliver[0]["exp_id"], [3, 1, 7])
            self.assertEqual(deliver[0]["len"], len(payload))
            names = [l["info"] for l in ea if l["event"] == "router_event" and l["name"] == "delivered"]
            self.assertEqual(names[0]["msg_id"], key.msg_id)
            sub = [l for l in ea if l["event"] == "submit"][0]
            self.assertEqual((sub["exp_id"], sub["key_msg_id"]), ([3, 1, 7], key.msg_id))
            self.assertEqual(ea[-1]["event"], "run_end")
            self.assertEqual([l for l in ea if l["event"] == "stats"][-1]["values"]["acked"], 1)
            # 本文はどこにも残らない
            for path in (la.path, lb.path):
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn(_SECRET, text)
                self.assertNotIn(_SECRET.encode("utf-8").hex(), text)


class ExpLogUnitTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = ExpLog(os.path.join(self.dir.name, "1.jsonl"), 1, "u")

    def tearDown(self):
        self.log.close()
        self.dir.cleanup()

    def _events(self, name):
        return [l for l in _read(self.log.path) if l["event"] == name]

    def test_first_seen(self):
        pkt = P.Packet(P.TYPE_DATA, 5, 1, 99, 2, 3, b"x" * 20).encode()
        self.log.rx(pkt, -100)
        self.log.rx(pkt, -101)
        self.log.rx(b"\x00garbage", -100)
        rx = self._events("rx")
        self.assertEqual([r["first_seen"] for r in rx], [True, False])
        self.assertEqual((rx[0]["src"], rx[0]["msg_id"], rx[0]["hops_taken"]), (5, 99, 1))
        self.assertEqual(len(self._events("rx_bad")), 1)

    def test_logging_store(self):
        st = LoggingStore(self.log, ":memory:")
        body = exp_payload(1, 1, 4, bytes(20))
        row = st.add_outbox(None, 11, 2, body, 0.0)
        st.update_outbox(row, 1.0, state=B.ST_SENT, mesh_msg_id=0x100)
        st.update_outbox(row, 2.0, state=B.ST_WAITING, retries=1, next_try_at=300.0)
        st.update_outbox(row, 3.0, state=B.ST_SENT, mesh_msg_id=0x101)    # 送り直しで新しい msg_id
        st.recover(4.0)
        self.assertIsNotNone(st.add_inbox(9, 1, 7, body, 5.0))
        self.assertIsNone(st.add_inbox(9, 1, 7, body, 5.0))       # 同じメッセージは重複として捨てる
        ob = self._events("outbox")
        self.assertEqual([o["op"] for o in ob], ["add", "update", "update", "update", "recover",
                                                 "inbox", "inbox"])
        self.assertTrue(all(o["exp_id"] == [1, 1, 4] for o in ob if o["op"] in ("add", "update")))
        self.assertEqual([o.get("mesh_msg_id") for o in ob[1:4]], [0x100, None, 0x101])
        self.assertEqual([o["duplicate"] for o in ob if o["op"] == "inbox"], [False, True])

    def test_write_failure_does_not_raise(self):
        def broken(_):
            raise OSError("disk full")
        self.log._f.write = broken
        with self.assertLogs("mesh.explog", level="WARNING") as cm:
            self.log.tx(b"\x02" * 20, TxMeta("origin", MessageKey(1, 1)))
            self.log.tx(b"\x02" * 20, TxMeta("origin", MessageKey(1, 2)))
        self.assertFalse(self.log.enabled)
        self.assertEqual(len(cm.output), 1)      # 警告は 1 回だけ

    def test_volume_and_seq(self):
        pkt = P.Packet(P.TYPE_DATA, 1, 2, 5, 3, 3, b"x" * 40).encode()
        meta = TxMeta("relay", MessageKey(1, 5))
        t0 = time.perf_counter()
        for _ in range(10_000):
            self.log.tx(pkt, meta)
        per_event = (time.perf_counter() - t0) / 10_000
        lines = _read(self.log.path)
        self.assertEqual([l["seq"] for l in lines], list(range(len(lines))))
        self.assertEqual(len(self._events("tx")), 10_000)
        self.assertLess(per_event, 0.005)        # 手元の PC の目安（実機は P0-4 で確認）

    def test_stats_delta(self):
        class _R:
            class stats:      # noqa: N801
                relayed = 0
        r = _R()
        self.log.stats(r)
        r.stats.relayed = 3
        self.log.stats(r)
        st = self._events("stats")
        self.assertEqual((st[0]["values"], st[1]["delta"]), ({"relayed": 0}, {"relayed": 3}))

    def test_deliver_without_exp_id(self):
        self.log.deliver(Delivery(3, 1, 9, _SECRET.encode("utf-8"), 2))
        d = self._events("deliver")[0]
        self.assertIsNone(d["exp_id"])
        with open(self.log.path, encoding="utf-8") as f:
            self.assertNotIn(_SECRET, f.read())


class SimEventLogTest(unittest.TestCase):
    """シミュレータのイベントログが、シミュレータの集計と一致する（分析スクリプトの検算に使う）。"""

    def test_counts_match_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            r = run_scenario(SCENARIOS["diamond4"], "routed_v2", 1, {"group_key": bytes(range(32))},
                             store_forward="on", drain=1800, with_records=True,
                             faults=[LinkOutage("isolate:4", 0, 600)], event_log_dir=d)
            tx, deliver, outbox = Counter(), 0, 0
            for name in sorted(os.listdir(r["event_log"])):
                lines = _read(os.path.join(r["event_log"], name))
                self.assertEqual([l["seq"] for l in lines], list(range(len(lines))))
                self.assertEqual(lines[0]["program"], "sim")
                for l in lines:
                    if l["event"] == "tx":
                        tx[l["kind"]] += 1
                    elif l["event"] == "deliver" and l["dest"] != P.BROADCAST_ADDR:
                        deliver += 1
                    elif l["event"] == "outbox":
                        outbox += 1
            self.assertEqual(dict(tx), r["tx_by_kind"])
            self.assertEqual(deliver, sum(m["delivery_counts"].get(str(m["dest"]), 0)
                                          for m in r["messages"] if not m["broadcast"]))
            self.assertGreater(outbox, 0)

    def test_off_by_default(self):
        r = run_scenario(SCENARIOS["line3"], "routed_v2", 1, {"group_key": bytes(range(32))})
        self.assertIsNone(r["event_log"])


if __name__ == "__main__":
    unittest.main()
