# -*- coding: utf-8 -*-
"""シミュレーション実験の実行（sim/experiments.py）・定義（experiments/sim/build_defs.py）・中継集合（P1-5）。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_sim_experiments.py" -v
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import random
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LPWA = os.path.dirname(HERE)
sys.path.insert(0, LPWA)

from sim.defaults import router_params  # noqa: E402
from sim.experiments import load_definition, run_definition  # noqa: E402
from sim.radio import Medium, RadioParams  # noqa: E402
from sim.scenarios import DIAMOND4_LINKS, LADDER6_LINKS, SCENARIOS, choose_relays, ladder, diamond, run_scenario  # noqa: E402


def _medium(positions, links):
    p = RadioParams(shadowing_sigma_db=0.0, fading_sigma_db=0.0, packet_error_rate=0.0)
    return Medium(positions, p, random.Random(0), mask={frozenset(l) for l in links})


class RelaySetTest(unittest.TestCase):
    def test_diamond(self):
        m = _medium(diamond(1000.0), DIAMOND4_LINKS)
        # 次数はみな 2 → 番号順に 1, 2, …。{1} だけでは 1→4 に道がない（2 か 3 が中継しない）
        self.assertEqual(choose_relays(m, "k_min", 4), [1, 2])
        # 中継の要 = 番号順で最初の、止めても残りがつながるノード = 1。残り {2, 3, 4} は 3–4–2 と
        # 4 が中継すればつながる（上位から 1, 2, 3, 4 の順に足す → 1 は止まっているので {2, 3, 4} まで要る）
        self.assertEqual(choose_relays(m, "k_plus", 4), [1, 2, 3, 4])

    def test_ladder_hop_limit(self):
        m = _medium(ladder(1000.0), LADDER6_LINKS)
        relays = choose_relays(m, "k_min", 4)
        self.assertTrue({2, 3, 4, 5} >= set(relays) - {1, 6})
        self.assertEqual(choose_relays(m, "k_min", 1), [1, 2, 3, 4, 5, 6])   # 届く範囲が 1 ホップでは無理

    def test_bad_policy(self):
        with self.assertRaises(ValueError):
            choose_relays(_medium(diamond(1000.0), DIAMOND4_LINKS), "k_max", 4)

    def test_run_scenario_relays_and_overrides(self):
        before = (SCENARIOS["diamond4"].messages, SCENARIOS["diamond4"].mean_interval)
        r = run_scenario(SCENARIOS["diamond4"], "managed_v2", 1, router_params("managed_v2"),
                         relays=[2], messages=7, mean_interval=5.0)
        self.assertEqual((SCENARIOS["diamond4"].messages, SCENARIOS["diamond4"].mean_interval), before)
        self.assertEqual((r["relays"], r["message_count"], r["unicast_count"]), ([2], 7, 7))
        self.assertEqual(r["routers"], [2])
        with self.assertRaises(ValueError):
            run_scenario(SCENARIOS["line3"], "flood_v1", 1, router_params("flood_v1"), relays=[2])


class DefinitionTest(unittest.TestCase):
    def test_build_defs(self):
        spec = importlib.util.spec_from_file_location("build_defs", os.path.join(LPWA, "experiments", "sim", "build_defs.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        defs = {f.__name__: f() for f in (mod.build_e1, mod.build_e2, mod.build_e3)}
        self.assertEqual([len(d["conditions"]) for d in defs.values()], [30, 32, 24])
        for d in defs.values():
            names = {c["condition"] for c in d["conditions"]}
            self.assertTrue(all(a in names and b in names for a, b in d["compare"]))
            self.assertEqual(d["seeds"], 50)
        # コミットした JSON と、今のスクリプトの出力が同じ（定義を書き換えずに実行していること）
        for name, d in zip(("E1", "E2", "E3"), defs.values()):
            with open(os.path.join(LPWA, "experiments", "sim", name + ".json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), json.loads(json.dumps(d)), name)
            load_definition(os.path.join(LPWA, "experiments", "sim", name + ".json"))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.def_path = os.path.join(self.dir, "T.json")
        with open(self.def_path, "w", encoding="utf-8") as f:
            json.dump({"name": "T", "seeds": 2, "taus": [30, 600], "margin": 0.03, "resamples": 50,
                       "conditions": [
                           {"condition": "T-M2", "scenario": "diamond4", "router": "managed_v2"},
                           {"condition": "T-M4", "scenario": "diamond4", "router": "routed_v2",
                            "store_forward": "on", "drain": 900,
                            "faults": [{"type": "link_outage", "links": "isolate:4", "start": 30,
                                        "duration": 300}]}],
                       "compare": [["T-M2", "T-M4"]]}, f)

    def _run(self, out, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return run_definition(self.def_path, out, log=lambda *a: None, **kw)

    def test_outputs_and_resume(self):
        out = os.path.join(self.dir, "a")
        res = self._run(out, jobs=1)
        for name in ("T-M2.jsonl", "T-M2.json", "T-M4.jsonl", "run_manifest.json",
                     os.path.join("report", "summary.md"), os.path.join("report", "compare.csv")):
            self.assertTrue(os.path.exists(os.path.join(out, name)), name)
        self.assertEqual(sorted(res["manifest"]["skipped"]), [])
        self.assertEqual([r["runs"] for r in res["report"]["summary"]], [2, 2])
        again = self._run(out, jobs=1, report=False)
        self.assertEqual(sorted(again["manifest"]["skipped"]), ["T-M2", "T-M4"])
        forced = self._run(out, jobs=1, report=False, force=True, only=["T-M2"])
        self.assertEqual(forced["manifest"]["skipped"], [])

    def test_parallel_matches_serial(self):
        a, b = os.path.join(self.dir, "s"), os.path.join(self.dir, "p")
        self._run(a, jobs=1, report=False)
        self._run(b, jobs=2, report=False)
        for name in ("T-M2.jsonl", "T-M4.jsonl"):
            with open(os.path.join(a, name), encoding="utf-8") as fa, open(os.path.join(b, name), encoding="utf-8") as fb:
                self.assertEqual(fa.read(), fb.read(), name)

    def test_bad_definition(self):
        bad = os.path.join(self.dir, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            json.dump({"name": "B", "seeds": 1, "conditions": [{"condition": "x", "scenario": "nowhere",
                                                                "router": "managed_v2"}]}, f)
        with self.assertRaises(ValueError):
            load_definition(bad)


if __name__ == "__main__":
    unittest.main()
