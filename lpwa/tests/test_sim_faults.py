# -*- coding: utf-8 -*-
"""シミュレータの障害モデル（リンクの途絶・ノードの停止と再起動）と研究用の指標のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_sim_faults.py" -v

docs/research/implementation_tasks.md P0-1。
"""
from __future__ import annotations

import json
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "fixtures"))

from make_sim_golden import CASES, GOLDEN_PATH, case_name, run_case  # noqa: E402
from mesh.core import Delivery, MessageKey, TxMeta  # noqa: E402
from sim.engine import Simulator  # noqa: E402
from sim.faults import (FaultSchedule, LinkOutage, NodeStop, RandomLinkOutage,  # noqa: E402
                        compile_faults, load_faults)
from sim.metrics import EXP_ID_LEN, MessageRecord, Metrics, exp_payload, parse_exp_id  # noqa: E402
from sim.radio import Medium, RadioParams, Transmission  # noqa: E402
from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402

_V2 = {"group_key": bytes(range(32))}


def _ideal(**kw) -> RadioParams:
    base = dict(shadowing_sigma_db=0.0, fading_sigma_db=0.0, packet_error_rate=0.0)
    base.update(kw)
    return RadioParams(**base)


class GoldenRegressionTest(unittest.TestCase):
    """障害を指定しないとき、障害モデルを入れる前と同じ結果になる。"""

    def test_matches_golden(self):
        with open(GOLDEN_PATH, encoding="utf-8") as f:
            golden = json.load(f)
        for case in CASES:
            name = case_name(*case)
            with self.subTest(name):
                got = json.loads(json.dumps(run_case(*case)))
                for key, want in golden[name].items():
                    self._same(got.get(key), want, "{} {}".format(name, key))

    def _same(self, got, want, where):
        if isinstance(want, float) and isinstance(got, float):
            self.assertAlmostEqual(got, want, delta=1e-9, msg=where)
        elif isinstance(want, dict) and isinstance(got, dict):
            self.assertEqual(set(got), set(want), where)
            for k in want:
                self._same(got[k], want[k], "{}.{}".format(where, k))
        else:
            self.assertEqual(got, want, where)


class FaultScheduleTest(unittest.TestCase):
    def test_is_down_and_merge(self):
        s = FaultSchedule()
        s.add_down(1, 2, 10.0, 20.0)
        s.add_down(2, 1, 15.0, 30.0)      # 向きは区別せず、重なりはまとめる
        s.add_down(1, 2, 50.0, 60.0)
        s.finalize()
        self.assertEqual(s.down_spans(1, 2), [(10.0, 30.0), (50.0, 60.0)])
        self.assertTrue(s.is_down(1, 2, 29.0, 29.5))
        self.assertTrue(s.is_down(2, 1, 5.0, 11.0))       # 送信の途中で切れる
        self.assertTrue(s.is_down(1, 2, 25.0, 55.0))
        self.assertFalse(s.is_down(1, 2, 30.0, 49.0))
        self.assertFalse(s.is_down(1, 3, 10.0, 20.0))
        self.assertEqual(s.first_start, 10.0)

    def test_compile_selectors(self):
        nodes = [1, 2, 3, 4]
        nb = {1: [2, 3], 2: [1, 4], 3: [1, 4], 4: [2, 3]}
        s = compile_faults([LinkOutage("isolate:4", start=10, duration=5),
                            NodeStop("central", at=1), NodeStop("central", at=2, down_for=3)],
                           nodes, lambda a: nb[a], lambda n, ex: [a for a in (2, 3) if a not in ex][0],
                           base=100.0, horizon=1000.0, seed=1)
        self.assertTrue(s.is_down(4, 2, 110.0, 110.1))
        self.assertTrue(s.is_down(1, 4, 114.0, 114.1))
        self.assertFalse(s.is_down(4, 2, 115.0, 116.0))
        self.assertEqual([(x.node, x.at, x.down_for) for x in s.stops], [(2, 101.0, None), (3, 102.0, 3)])

    def test_random_outage_is_reproducible_and_bounded(self):
        def make(seed):
            return compile_faults([RandomLinkOutage("all", mean_up=50, mean_down=10)], [1, 2, 3],
                                  lambda a: [b for b in (1, 2, 3) if b != a], lambda n, ex: None,
                                  base=0.0, horizon=500.0, seed=seed)
        a, b, c = make(7), make(7), make(8)
        self.assertEqual(a.down_spans(1, 2), b.down_spans(1, 2))
        self.assertNotEqual(a.down_spans(1, 2), c.down_spans(1, 2))
        for x, y in [(1, 2), (1, 3), (2, 3)]:
            self.assertTrue(all(0.0 <= t0 < t1 <= 500.0 for t0, t1 in a.down_spans(x, y)))

    def test_load_faults(self):
        fs = load_faults([{"type": "link_outage", "links": [[1, 2]], "start": 1, "duration": 2},
                          {"type": "node_stop", "node": "central", "at": 5}])
        self.assertIsInstance(fs[0], LinkOutage)
        self.assertIsInstance(fs[1], NodeStop)
        with self.assertRaises(ValueError):
            load_faults([{"type": "meteor", "at": 1}])


class MediumCutTest(unittest.TestCase):
    """1 と 2 は 3 から等距離（同時に送ると衝突）。2–3 のリンクを切ったときの扱い。"""

    def _medium(self, **kw):
        p = _ideal()
        d = p.nominal_range_m() * 0.5
        return Medium({1: (-d, 0), 2: (d, 0), 3: (0, 0)}, p, random.Random(0), **kw)

    def _run(self, medium):
        a = Transmission(1, b"x", TxMeta("origin"), 0.0, 0.2)
        b = Transmission(2, b"x", TxMeta("origin"), 0.1, 0.3)
        medium.begin(a)
        medium.begin(b)
        return ({r: why for r, _, why in medium.receptions(a, lambda n: True)},
                {r: why for r, _, why in medium.receptions(b, lambda n: True)})

    def _outage_2_3(self):
        s = FaultSchedule()
        s.add_down(2, 3, 0.0, 10.0)
        s.finalize()
        return s

    def test_outage_blackout_removes_signal_and_interference(self):
        ra, rb = self._run(self._medium(faults=self._outage_2_3(), cut_mode="blackout"))
        self.assertEqual(ra[3], "ok")          # 2 の電波は 3 に届かないので衝突しない
        self.assertEqual(rb[3], "outage")

    def test_outage_filter_keeps_interference(self):
        ra, rb = self._run(self._medium(faults=self._outage_2_3(), cut_mode="filter"))
        self.assertEqual(ra[3], "collision")   # 3 は捨てるだけで、電波は干渉として残る
        self.assertEqual(rb[3], "outage")

    def test_no_cut_is_collision(self):
        ra, _ = self._run(self._medium())
        self.assertEqual(ra[3], "collision")

    def test_mask(self):
        mask = {frozenset((1, 3)), frozenset((1, 2))}
        black = self._medium(mask=mask)
        self.assertEqual(sorted(black.neighbors(3)), [1])
        _, rb = self._run(black)
        self.assertNotIn(3, rb)                # blackout のマスクは「リンクがない」のと同じ
        _, rb = self._run(self._medium(mask=mask, cut_mode="filter"))
        self.assertEqual(rb[3], "masked")

    def test_bad_cut_mode(self):
        with self.assertRaises(ValueError):
            self._medium(cut_mode="tunnel")


class _Recorder:
    """受信と送信を記録するだけの Router（世代の確認用）。"""
    name = "recorder"

    def __init__(self, ctx, label):
        self.ctx, self.label = ctx, label
        self.received = []
        self.fired = []

    def start(self):
        pass

    def send(self, dest, payload):
        self.ctx.transmit(payload, TxMeta("origin", MessageKey(self.ctx.address, 0)))
        return MessageKey(self.ctx.address, 0)

    def on_receive(self, pkt, rssi):
        self.received.append(pkt)


class NodeRestartTest(unittest.TestCase):
    def _sim(self):
        p = _ideal()
        d = p.nominal_range_m() * 0.5
        labels = iter(range(100))
        return Simulator({1: (0, 0), 2: (d, 0)}, lambda ctx: _Recorder(ctx, next(labels)), p, seed=1)

    def test_old_timers_do_not_fire_after_restart(self):
        sim = self._sim()
        node = sim.nodes[1]
        old = node.router
        node.call_later(5.0, lambda: old.fired.append("old"))
        sim.stop_node(1, at=1.0, down_for=2.0)
        sim.run(10.0)
        self.assertIsNot(node.router, old)
        self.assertEqual(old.fired, [])
        self.assertEqual([e[0] for e in sim.metrics.node_events], ["stop", "restart"])

    def test_packet_queued_before_stop_is_not_sent_after_restart(self):
        sim = self._sim()
        sim.nodes[1].router.send(2, b"before")       # UART 転送中に止まる
        sim.stop_node(1, at=0.01, down_for=0.01)
        sim.run(5.0)
        self.assertEqual(sim.nodes[2].router.received, [])
        self.assertEqual(sum(sim.metrics.tx_by_kind.values()), 0)

    def test_restarted_node_sends_and_receives(self):
        sim = self._sim()
        sim.stop_node(2, at=1.0, down_for=1.0)
        sim.schedule(0.5, lambda: sim.nodes[1].router.send(2, b"during-up"))
        sim.schedule(1.5, lambda: sim.nodes[1].router.send(2, b"while-down"))
        sim.schedule(3.0, lambda: sim.nodes[1].router.send(2, b"after"))
        sim.run(10.0)
        self.assertEqual(sim.retired_routers[0].received, [b"during-up"])
        self.assertEqual(sim.nodes[2].router.received, [b"after"])

    def test_v2_restart_keeps_identity_and_new_boot_id(self):
        sc = SCENARIOS["diamond4"]
        r = run_scenario(sc, "routed_v2", 2, dict(_V2), faults=[NodeStop(2, at=60, down_for=300)])
        self.assertEqual((r["node_stops"], r["node_restarts"]), (1, 1))
        self.assertEqual(r["stopped_nodes"], [2])
        self.assertEqual(r["router_stats"].get("key_conflicts", 0), 0)   # 鍵が変わっていない
        self.assertIsNotNone(r["unicast_delivery_post_fault"])


class ScenarioFaultTest(unittest.TestCase):
    def test_small_topologies_have_no_direct_link(self):
        for name, (s, d) in {"line3": (1, 3), "diamond4": (1, 4), "ladder6": (1, 6)}.items():
            with self.subTest(name):
                r = run_scenario(SCENARIOS[name], "managed_v2", 1, {**_V2, "hop_limit": 0})
                self.assertEqual(r["unicast_delivery"], 0.0)   # M0（中継なし）では届かない
                r = run_scenario(SCENARIOS[name], "managed_v2", 1, dict(_V2))
                self.assertGreater(r["unicast_delivery"], 0.8)

    def test_faults_do_not_change_send_schedule(self):
        sc = SCENARIOS["random20"]
        base = run_scenario(sc, "managed_v2", 3, dict(_V2), with_records=True)
        hit = run_scenario(sc, "managed_v2", 3, dict(_V2), with_records=True,
                           faults=[RandomLinkOutage("all", mean_up=120, mean_down=30)])
        key = lambda m: (m["sent_at"], m["src"], m["dest"])  # noqa: E731
        self.assertEqual([key(m) for m in base["messages"]], [key(m) for m in hit["messages"]])
        self.assertGreater(hit["rx_results"].get("outage", 0), 0)
        again = run_scenario(sc, "managed_v2", 3, dict(_V2), with_records=True,
                             faults=[RandomLinkOutage("all", mean_up=120, mean_down=30)])
        self.assertEqual(hit, again)

    def test_isolating_destination_blocks_then_recovers(self):
        sc = SCENARIOS["line3"]
        r = run_scenario(sc, "managed_v2", 1, dict(_V2), with_records=True,
                         faults=[LinkOutage("isolate:3", start=0, duration=300)])
        base = sc.warmup
        for m in r["messages"]:
            t = m["sent_at"]
            if base + 5 < t < base + 290:
                self.assertIsNone(m["latency"], "途絶中は届かない")
        self.assertTrue(any(m["latency"] is not None for m in r["messages"] if m["sent_at"] > base + 310))
        self.assertEqual(r["fault_start"], base)


class MetricsTest(unittest.TestCase):
    def test_exp_payload_roundtrip(self):
        body = exp_payload(7, 0x1234, 99, bytes(30))
        self.assertEqual(len(body), 30)
        self.assertEqual(parse_exp_id(body), (7, 0x1234, 99))
        self.assertIsNone(parse_exp_id(b"hello world"))
        with self.assertRaises(ValueError):
            exp_payload(1, 1, 1, bytes(EXP_ID_LEN - 1))

    def _metrics(self):
        m = Metrics()
        k1, k2 = MessageKey(1, 10), MessageKey(1, 11)
        m.on_origin(k1, MessageRecord(1, 3, 0.0, frozenset([3]), 2, exp_id=(0, 1, 0)))
        m.on_origin(k2, MessageRecord(1, 3, 100.0, frozenset([3]), 2, exp_id=(0, 1, 1)))
        return m, k1, k2

    def test_duplicates_alias_and_taus(self):
        m, k1, k2 = self._metrics()
        p1 = exp_payload(0, 1, 0, bytes(30))
        m.on_deliver(3, Delivery(1, 3, 10, p1), 20.0)
        # 蓄積転送の送り直し（別の msg_id）。実験 ID で同じメッセージとして数える
        resend = MessageKey(1, 99)
        m.alias(resend, (0, 1, 0))
        m.on_tx(1, TxMeta("origin", resend), 0.15)
        m.on_deliver(3, Delivery(1, 3, 99, p1), 700.0)
        s = m.summary(duration=1000.0, taus=(30.0, 600.0))
        self.assertEqual(s["unicast_delivery"], 0.5)
        self.assertEqual(s["unicast_delivery_by_tau"], {"30": 0.5, "600": 0.5})
        self.assertEqual(s["dup_app_rate"], 1.0)                 # 届いた 1 件に重複 1 回
        self.assertEqual(m.messages[k1].tx_count, 1)             # 送り直しの送信も元のメッセージに数える
        self.assertAlmostEqual(s["airtime_per_delivered"], 0.15)
        self.assertEqual(m.messages[k1].latency(), 20.0)         # 遅延は最初に届いた時刻で

    def test_pre_post_fault(self):
        m, k1, k2 = self._metrics()
        m.fault_start = 50.0
        m.on_deliver(3, Delivery(1, 3, 10, exp_payload(0, 1, 0, bytes(30))), 1.0)
        s = m.summary(duration=200.0)
        self.assertEqual((s["unicast_delivery_pre_fault"], s["unicast_delivery_post_fault"]), (1.0, 0.0))


if __name__ == "__main__":
    unittest.main()
