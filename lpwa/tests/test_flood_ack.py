# -*- coding: utf-8 -*-
"""C'（M2A）= 全員で中継（管理型フラッディング）+ 受信確認・再送 のテスト。

routed_v2 を direct_attempts = 0 で使う。学んだ経路は使わず、毎回 WANT_ACK つきのフラッディングで送り、
ACK・再送のしかたは M3（routed_v2 の既定）と同じ。E3c で M2 と M3 の差を 2 要因に分けるのに使う。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_flood_ack.py" -v
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LPWA = os.path.dirname(HERE)
sys.path.insert(0, LPWA)
sys.path.insert(0, HERE)

from mesh.reliable import ReliableRouter  # noqa: E402
from sim.defaults import router_params  # noqa: E402
from sim.engine import Simulator  # noqa: E402
from sim.experiments import load_definition  # noqa: E402
from sim.metrics import MessageRecord  # noqa: E402
from sim.scenarios import SCENARIOS, line, run_scenario  # noqa: E402
from test_reliable import GROUP_KEY, _ideal  # noqa: E402


class FloodAckOnSim(unittest.TestCase):
    def _sim(self, n=5, **kw):
        self.events: list[tuple[int, str, dict]] = []
        params = dict(hop_limit=3, group_key=GROUP_KEY, startup_announce_spread=200.0, direct_attempts=0)
        params.update(kw)

        def factory(ctx):
            return ReliableRouter(ctx, on_event=lambda e, i, a=ctx.address: self.events.append((a, e, i)),
                                  **params)
        sim = Simulator(line(n, _ideal().nominal_range_m(margin_db=8.0)), factory, _ideal(), seed=4)
        sim.run(300.0)      # ANNOUNCE が行き渡るまで
        return sim

    def _send(self, sim, src, dest, wait=60.0):
        key = sim.nodes[src].router.send(dest, b"hello")
        sim.metrics.on_origin(key, MessageRecord(src, dest, sim.now, frozenset([dest]), None))
        sim.run(sim.now + wait)
        return key, sim.metrics.messages[key]

    def test_never_uses_learned_route(self):
        sim = self._sim()
        r = sim.nodes[1].router
        for _ in range(3):
            key, rec = self._send(sim, 1, 5)
            self.assertIn(5, rec.receivers)
        self.assertIsNotNone(r.route_for(5), "経路は学んでいる（使わないだけ）")
        self.assertEqual(r.stats.direct_sent, 0)
        self.assertEqual(r.stats.flood_sent, 3)
        self.assertEqual(r.stats.acked, 3, "ACK が戻って届いたと分かる")
        self.assertEqual(len([1 for a, e, _ in self.events if a == 1 and e == "delivered"]), 3)

    def test_retries_like_m3_then_gives_up(self):
        sim = self._sim(n=3)
        r = sim.nodes[1].router
        self._send(sim, 1, 3)
        sim.nodes[3].kill()
        before = r.stats.flood_sent
        self._send(sim, 1, 3, wait=900)
        self.assertEqual(r.stats.flood_sent - before, r.max_attempts, "max_attempts 回送ってあきらめる")
        self.assertEqual(r.max_attempts, 4, "M3 と同じ既定値")
        self.assertEqual(r.stats.direct_sent, 0)
        self.assertTrue(any(e == "send_failed" for a, e, _ in self.events if a == 1))

    def test_ack_settings_match_m3(self):
        """direct_attempts 以外の ACK・再送の設定は routed_v2 の既定（= M3）と同じ。"""
        sim = self._sim(n=2)
        sim_m3 = self._sim(n=2, direct_attempts=2)
        a, b = sim.nodes[1].router, sim_m3.nodes[1].router
        for name in ("max_attempts", "hop_retries", "route_ttl", "airtime_budget", "budget_ratio",
                     "broadcast_retry", "track_ack_hops"):
            self.assertEqual(getattr(a, name), getattr(b, name), name)
        self.assertEqual(a._e2e_timeout(False, 3, 60, 1), b._e2e_timeout(False, 3, 60, 1))


class FloodAckScenario(unittest.TestCase):
    def test_run_scenario_with_override(self):
        params = router_params("routed_v2")
        params["direct_attempts"] = 0
        r = run_scenario(SCENARIOS["diamond4"], "routed_v2", 1, params, messages=10, mean_interval=20.0)
        st = r["router_stats"]
        self.assertEqual(st["direct_sent"], 0)
        self.assertGreater(st["flood_sent"], 0)
        self.assertGreater(st["acks_sent"], 0)

    def test_default_routed_v2_still_uses_routes(self):
        """既定の routed_v2（M3）の動作は変わらない: 経路を学べば DIRECT で送る。"""
        r = run_scenario(SCENARIOS["diamond4"], "routed_v2", 1, router_params("routed_v2"),
                         messages=10, mean_interval=20.0)
        self.assertGreater(r["router_stats"]["direct_sent"], 0)


class E3cDefinition(unittest.TestCase):
    def _mod(self):
        spec = importlib.util.spec_from_file_location(
            "build_defs", os.path.join(LPWA, "experiments", "sim", "build_defs.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_shape(self):
        d = self._mod().build_e3c()
        self.assertEqual(d["name"], "E3c")
        self.assertEqual(d["seeds"], 50)
        self.assertEqual(len(d["conditions"]), 24)
        self.assertEqual(len(d["compare"]), 24)
        by = {c["condition"]: c for c in d["conditions"]}
        self.assertTrue(all(a in by and b in by for a, b in d["compare"]))
        c = by["E3c-T4-I05-M2A"]
        self.assertEqual((c["router"], c["router_overrides"], c["store_forward"], c["prekeyed"]),
                         ("routed_v2", {"direct_attempts": 0}, "off", True))
        self.assertEqual((by["E3c-T2-I02-M2A"]["messages"], by["E3c-T2-I02-M2A"]["mean_interval"]), (900, 2))
        self.assertNotIn("router_overrides", by["E3c-T2-I60-M3"])
        self.assertEqual(by["E3c-T2-I60-M2"]["router"], "managed_v2")

    def test_m2_m3_match_e3(self):
        """M2・M3 の条件は E3 と同じ中身（名前だけ違う）。E3 の結果と比べられる。"""
        mod = self._mod()
        e3 = {c["condition"].replace("E3-", "", 1): {k: v for k, v in c.items() if k != "condition"}
              for c in mod.build_e3()["conditions"]}
        for c in mod.build_e3c()["conditions"]:
            if c["condition"].endswith(("-M2", "-M3")):
                rest = {k: v for k, v in c.items() if k != "condition"}
                self.assertEqual(rest, e3[c["condition"].replace("E3c-", "", 1)], c["condition"])

    def test_committed_json_matches(self):
        path = os.path.join(LPWA, "experiments", "sim", "E3c.json")
        if not os.path.exists(path):
            self.skipTest("E3c.json はまだ作っていない")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), json.loads(json.dumps(self._mod().build_e3c())))
        load_definition(path)


if __name__ == "__main__":
    unittest.main()
