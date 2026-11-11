# -*- coding: utf-8 -*-
"""送信時間の上限（mesh/airtime_cap.py・airtime_cap_mode="priority"）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_airtime_cap.py" -v
"""
from __future__ import annotations

import configparser
import os
import sys
import tempfile
import unittest
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mesh import packet as P  # noqa: E402
from mesh.airtime import lora_airtime  # noqa: E402
from mesh.airtime_cap import (TIER_CONTROL, TIER_DATA, TIER_RELAY, AirtimeLog,  # noqa: E402
                              tier_of)
from mesh.config import load_mesh_config, make_router_factory  # noqa: E402
from mesh.core import TxMeta  # noqa: E402
from mesh.identity import AnnounceInfo, Identity  # noqa: E402
from mesh.reliable import ReliableRouter  # noqa: E402
from mesh.router import _E220_OVERHEAD, ManagedFloodRouter  # noqa: E402
from sim.defaults import router_params  # noqa: E402
from sim.metrics import Metrics  # noqa: E402
from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402
from test_mesh_v2 import _Ctx  # noqa: E402

GROUP_KEY = bytes(range(32))


def _air(pkt: P.Packet) -> float:
    return lora_airtime(len(pkt.encode()) + _E220_OVERHEAD)


def _sent_air(ctx) -> float:
    return sum(lora_airtime(len(x) + _E220_OVERHEAD) for x in ctx.sent)


def _make(cls, addr=5, **kw):
    ctx = _Ctx(address=addr)
    params = dict(group_key=GROUP_KEY, announce_interval=None)
    params.update(kw)
    return ctx, cls(ctx, **params)


def _learn(r, addr: int) -> Identity:
    peer = Identity.generate()
    r.nodedb.learn(addr, AnnounceInfo(peer.ed_pub, peer.dh_pub, "CLIENT", ""), 0)
    return peer


class AirtimeLogTest(unittest.TestCase):
    def test_window(self):
        log = AirtimeLog(window=100)
        log.add(0, 1.0)
        log.add(50, 2.0)
        self.assertEqual(log.used(50), 3.0)
        self.assertEqual(log.used(100), 3.0, "ちょうど窓の長さ前の送信はまだ数える")
        self.assertEqual(log.used(100.5), 2.0)
        self.assertEqual(log.used(151), 0.0)

    def test_bad_window(self):
        with self.assertRaises(ValueError):
            AirtimeLog(window=0)


class TierTest(unittest.TestCase):
    def test_tiers(self):
        me = 5
        for t in (P.TYPE_ACK, P.TYPE_NACK, P.TYPE_HOP_ACK):
            self.assertEqual(tier_of(P.Packet(t, 1, 2, 1, 0, 0, flags=P.FLAG_DIRECT), me), TIER_CONTROL)
        flood_other = P.Packet(P.TYPE_DATA, 1, 2, 1, 2, 3)
        self.assertEqual(tier_of(flood_other, me), TIER_RELAY)
        announce_other = P.Packet(P.TYPE_ANNOUNCE, 1, P.BROADCAST_ADDR, 1, 2, 3)
        self.assertEqual(tier_of(announce_other, me), TIER_RELAY)
        own = P.Packet(P.TYPE_DATA, me, 2, 1, 3, 3)
        self.assertEqual(tier_of(own, me), TIER_DATA)
        direct_other = P.Packet(P.TYPE_DATA, 1, 2, 1, 1, 1, flags=P.FLAG_DIRECT, path=(me,))
        self.assertEqual(tier_of(direct_other, me), TIER_DATA, "DIRECT の転送は中継の枠ではない")


class LegacyTest(unittest.TestCase):
    """既定（legacy）では、これまでどおり上限をかけない。"""

    def test_managed_has_no_cap(self):
        ctx, r = _make(ManagedFloodRouter, airtime_budget=0.001)
        for _ in range(5):
            r.send(P.BROADCAST_ADDR, b"x" * 40)
        self.assertEqual(len(ctx.sent), 5)
        self.assertEqual(r.stats.cap_drops_data, 0)

    def test_reliable_still_sends_own_messages_over_budget(self):
        ctx, r = _make(ReliableRouter, airtime_budget=0.001)
        _learn(r, 2)
        for _ in range(3):
            r.send(2, b"x" * 40)
        self.assertEqual(len(ctx.sent), 3, "legacy は自分のメッセージを止めない（results_sim.md §5.3）")

    def test_bad_mode(self):
        with self.assertRaises(ValueError):
            _make(ManagedFloodRouter, airtime_cap_mode="delay")
        with self.assertRaises(ValueError):
            _make(ManagedFloodRouter, airtime_cap_mode="priority", budget_ratio=0.9, data_ratio=0.8)


class PriorityTest(unittest.TestCase):
    def _over(self, cls, budget_pkts: float, **kw):
        """自分のメッセージ 1 つ分の送信時間 × budget_pkts の予算のルーター。"""
        one = _air(P.Packet(P.TYPE_GROUP_DATA, 5, P.BROADCAST_ADDR, 1, 3, 3, b"\0" * 140))
        return _make(cls, airtime_cap_mode="priority", airtime_budget=one * budget_pkts, **kw)

    def test_own_messages_stop_at_data_ratio(self):
        ctx, r = _make(ManagedFloodRouter, airtime_cap_mode="priority", airtime_budget=10.0)
        for _ in range(500):
            r.send(P.BROADCAST_ADDR, b"x" * 40)
        self.assertLessEqual(_sent_air(ctx), 10.0 * 0.95 + 1e-9)
        self.assertGreater(_sent_air(ctx), 10.0 * 0.95 - 0.2)
        self.assertGreater(r.stats.cap_drops_data, 0)
        self.assertEqual(len(ctx.sent) + r.stats.cap_drops_data, 500)

    def test_window_frees_budget(self):
        ctx, r = _make(ManagedFloodRouter, airtime_cap_mode="priority", airtime_budget=1.0,
                       airtime_window=60.0)
        for _ in range(50):
            r.send(P.BROADCAST_ADDR, b"x" * 40)
        n = len(ctx.sent)
        ctx.advance(61)
        r.send(P.BROADCAST_ADDR, b"x" * 40)
        self.assertEqual(len(ctx.sent), n + 1, "窓から出た分はまた使える")

    def test_flood_relay_stops_at_budget_ratio(self):
        ctx, r = _make(ReliableRouter, airtime_cap_mode="priority", airtime_budget=10.0)
        src = _learn(r, 1)
        while _sent_air(ctx) < 10.0 * 0.85:     # 自分の送信で 80% を超えさせる
            r.send(P.BROADCAST_ADDR, b"x" * 40)
        n = len(ctx.sent)
        base = P.Packet(P.TYPE_GROUP_DATA, 1, P.BROADCAST_ADDR, 7, 3, 3)
        pkt = replace(base, body=src.seal_group(base.aad(), b"x", GROUP_KEY, 0))
        r.on_receive(pkt.encode(), -110)
        ctx.advance(100)
        relayed = [P.Packet.decode(x) for x in ctx.sent[n:] if P.Packet.decode(x).src == 1]
        self.assertEqual(relayed, [])
        self.assertEqual(r.stats.cap_drops_relay, 1)
        self.assertEqual(r.stats.relayed, 0, "捨てた中継は relayed に数えない")
        self.assertEqual(r.stats.budget_drops, 0, "priority では legacy の予約時の判定を使わない")

    def test_ack_is_sent_above_data_ratio(self):
        ctx, r = _make(ReliableRouter, addr=4, airtime_cap_mode="priority", airtime_budget=10.0)
        src = _learn(r, 1)
        while r.stats.cap_drops_data == 0:      # データの枠（95%）を使い切る
            r.send(P.BROADCAST_ADDR, b"x" * 40)
        self.assertGreater(_sent_air(ctx), 10.0 * 0.95 - 0.2)
        n = len(ctx.sent)
        # 1 → 4 の DIRECT（1 ホップ）。宛先の 4 は ACK を返す
        base = P.Packet(P.TYPE_DATA, 1, 4, 99, 0, 0, flags=P.FLAG_WANT_ACK | P.FLAG_DIRECT)
        pkt = replace(base, body=src.seal_data(base.aad(), b"hello", r.identity.dh_pub))
        r.on_receive(pkt.encode(), -100)
        types = [P.Packet.decode(x).type for x in ctx.sent[n:]]
        self.assertEqual(types, [P.TYPE_ACK])
        self.assertLessEqual(_sent_air(ctx), 10.0 + 1e-9)

    def test_dropped_origin_is_not_a_route_failure(self):
        ctx, r = _make(ReliableRouter, airtime_cap_mode="priority", airtime_budget=0.001)
        _learn(r, 2)
        r.links.observe(5, 2, 15, 0)            # 2 への経路は分かっている（DIRECT で送るはず）
        r.send(2, b"x" * 40)
        self.assertEqual(ctx.sent, [])
        out = next(iter(r._outgoing.values()))
        self.assertEqual(out.direct_tries, 0, "送れなかった試行は DIRECT の失敗に数えない")
        self.assertIsNone(out.last_route)
        self.assertEqual(r.stats.direct_sent, 0)
        self.assertEqual(r._hop_waits, {}, "送っていないので区間の確認は始めない")
        ctx.advance(1000)
        self.assertGreater(r.links.quality(5, 2, ctx.t), 10, "リンクを悪く見積もらない")

    def test_dropped_direct_forward_is_not_marked_seen(self):
        ctx, r = _make(ReliableRouter, addr=2, airtime_cap_mode="priority", airtime_budget=0.001)
        src = _learn(r, 1)
        _learn(r, 3)
        base = P.Packet(P.TYPE_DATA, 1, 3, 77, 1, 1, flags=P.FLAG_WANT_ACK | P.FLAG_DIRECT, path=(2,))
        pkt = replace(base, body=src.seal_data(base.aad(), b"x", Identity.generate().dh_pub))
        r.on_receive(pkt.encode(), -100)
        ctx.advance(10)
        self.assertEqual(ctx.sent, [])
        self.assertFalse(r._is_seen(pkt.dedup_key, ctx.t), "転送できなかったので受け取り済みにしない")
        # 前の区間が送り直してきても、HOP_ACK（先へ渡した）は返さない
        r.on_receive(pkt.encode(), -100)
        ctx.advance(10)
        self.assertEqual([P.Packet.decode(x).type for x in ctx.sent], [])
        self.assertEqual(r.stats.hop_acks_sent, 0)


class ConfigTest(unittest.TestCase):
    def _cfg(self, d, **kw):
        cfg = configparser.ConfigParser()
        cfg["E220-900JP"] = {"own_address": "2", "state_dir": d, **kw}
        return cfg

    def test_default_is_legacy(self):
        with tempfile.TemporaryDirectory() as d:
            mc = load_mesh_config(self._cfg(d), os.path.join(d, "setting.ini"))
            self.assertEqual(mc.airtime_cap_mode, "legacy")
            factory, _, _ = make_router_factory(mc)
            self.assertEqual(factory(_Ctx(2)).airtime_cap_mode, "legacy")

    def test_priority_for_both_routings(self):
        with tempfile.TemporaryDirectory() as d:
            for routing in ("routed", "flood"):
                mc = load_mesh_config(self._cfg(os.path.join(d, routing), routing=routing,
                                                airtime_cap_mode="Priority", airtime_budget_sec="100"),
                                      os.path.join(d, "setting.ini"))
                r = make_router_factory(mc)[0](_Ctx(2))
                self.assertEqual((r.airtime_cap_mode, r.airtime_budget), ("priority", 100.0))

    def test_bad_mode(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                load_mesh_config(self._cfg(d, airtime_cap_mode="delay"), os.path.join(d, "setting.ini"))


class WindowMetricTest(unittest.TestCase):
    def test_max_airtime_in_window(self):
        m = Metrics()
        meta = TxMeta("origin")
        for t, a in ((0, 1.0), (10, 2.0), (95, 4.0), (300, 0.5)):
            m.on_tx(1, meta, a, t)
        m.on_tx(2, meta, 5.0, 0)
        self.assertEqual(m.max_airtime_in_window(100), 7.0)    # ノード 1 の 0〜100 秒
        self.assertEqual(m.max_airtime_in_window(50), 5.0)     # ノード 2
        m.on_tx(3, meta, 1.0)                                   # 時刻なし（古い呼び方）は数えない
        self.assertEqual(m.max_airtime_in_window(1000), 7.5)


class SimulationTest(unittest.TestCase):
    """シミュレータで、混んだ菱形でもどの窓をとっても上限を超えない。"""

    def _run(self, router, budget, window, mode="priority", seed=1):
        params = router_params(router)
        params.update(airtime_cap_mode=mode, airtime_budget=budget, airtime_window=window)
        return run_scenario(SCENARIOS["diamond4"], router, seed, params, messages=150, mean_interval=2.0)

    def test_cap_holds_in_any_window(self):
        for router in ("routed_v2", "managed_v2"):
            with self.subTest(router):
                r = self._run(router, budget=6.0, window=1800.0)
                st = r["router_stats"]
                self.assertGreater(st["cap_drops_data"] + st["cap_drops_relay"], 0)
                # 30 分の窓で 6 秒（試行は約 7 分なので全体が 1 つの窓に入る）。
                # E220 の送信待ちで実際の開始が少し遅れる分（1 パケット程度）は許す
                self.assertLessEqual(r["max_airtime_any_30min"], 6.0 + 0.2)

    def test_legacy_exceeds_and_priority_does_not(self):
        legacy = self._run("routed_v2", budget=6.0, window=1800.0, mode="legacy")
        self.assertGreater(legacy["max_airtime_any_30min"], 6.0 * 1.5, "legacy は上限を超える（比較の前提）")
        self.assertEqual(legacy["router_stats"]["cap_drops_data"], 0)



class E3capDefinitionTest(unittest.TestCase):
    """E3cap は上限（router_overrides）と条件名のほかは E3 と同じ。"""

    def test_same_as_e3_except_cap(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        "experiments", "sim"))
        import build_defs as B
        from sim.experiments import load_definition
        e3, cap = B.build_e3(), B.build_e3cap()
        self.assertEqual(len(cap["conditions"]), 2 * len(e3["conditions"]))
        by_name = {c["condition"]: c for c in e3["conditions"]}
        for c in cap["conditions"]:
            v = c["condition"].split("-")[1]
            orig = by_name[c["condition"].replace("E3cap-{}-".format(v), "E3-", 1)]
            self.assertEqual({k: x for k, x in c.items() if k not in ("condition", "router_overrides")},
                             {k: x for k, x in orig.items() if k != "condition"})
            self.assertEqual(c["router_overrides"]["airtime_cap_mode"], "priority")
        for k in ("seeds", "taus", "margin", "resamples", "report_seed"):
            self.assertEqual(cap[k], e3[k])
        path = os.path.join(os.path.dirname(B.__file__), "E3cap.json")
        self.assertEqual(load_definition(path)["conditions"], cap["conditions"], "E3cap.json が古い")


if __name__ == "__main__":
    unittest.main()
