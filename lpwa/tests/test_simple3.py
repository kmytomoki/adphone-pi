# -*- coding: utf-8 -*-
"""3 台の単純なシミュレーション（sim/simple3.py）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_simple3.py" -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sim import simple3 as S3  # noqa: E402
from sim.viz.session import LiveSession  # noqa: E402

COND = S3.load_conditions()


class Definition(unittest.TestCase):
    def test_triangle_is_one_km_on_each_side(self):
        session = LiveSession(S3._session_config(COND, "M0", 1, None))
        params = session.params
        expected = params.tx_power_dbm - params.path_loss(1000.0)
        self.assertEqual(sorted(session.sim.nodes), [1, 2, 3])
        for a, b in ((1, 2), (1, 3), (2, 3)):
            self.assertAlmostEqual(session.sim.medium.mean_rssi(a, b), expected, places=6)

    def test_packet_length_in_conditions_is_real(self):
        session = LiveSession(S3._session_config(COND, "M0", 1, None))
        session.send(1, 3)
        session.advance(1.0)
        tx = [e for e in session.trace.events if e["k"] == "tx"][0]
        self.assertEqual(tx["pkt"]["len"], COND["packet_len_bytes"])

    def test_viz_config_loads_and_is_silent_until_sending(self):
        path = os.path.join(os.path.dirname(HERE), "experiments", "simple3", "triangle3.json")
        with open(path, encoding="utf-8") as f:
            session = LiveSession(json.load(f)["config"])
        self.assertEqual(sorted(session.sim.nodes), [1, 2, 3])
        session.advance(1000.0)
        self.assertEqual(session.trace.events, [])      # ANNOUNCE を止めている

    def test_m0_never_relays_and_other_methods_keep_defaults(self):
        self.assertEqual(LiveSession({"preset": "line3", "method": "M0", "hop_limit": 3}).rparams["hop_limit"], 0)
        m2 = LiveSession({"preset": "line3", "method": "M2"}).rparams
        self.assertEqual(m2["hop_limit"], 3)
        self.assertEqual(m2["announce_interval"], 900.0)


class Sequential(unittest.TestCase):
    def test_all_arrive_without_collision_at_computed_time(self):
        t = S3.run_trial(COND, "sequential", None, 1)
        self.assertEqual(t["received"], 200)
        self.assertEqual(t["collisions"], 0)
        self.assertEqual(t["tx_by_kind"], {"origin": 200})
        p = S3.radio_params(COND)
        n = COND["packet_len_bytes"]
        computed = 199 * S3.slot_sec(COND) + p.airtime(n) + 2 * p.uart_time(n)
        self.assertAlmostEqual(t["completion"], computed, places=6)


class RandomPattern(unittest.TestCase):
    def test_matches_independent_timing_calculation(self):
        """シミュレータを使わない計算（送信待ちを入れた重なりの判定）と個数が一致する。"""
        for w in COND["windows_sec"]:
            for seed in (1, 2, 3):
                with self.subTest(window=w, seed=seed):
                    t = S3.run_trial(COND, "random", w, seed)
                    schedule = S3.random_schedule(COND, w, seed)
                    self.assertEqual(t["received"], S3.survivors_by_timing(COND, schedule))

    def test_close_to_theory_when_load_is_low(self):
        trials = [S3.run_trial(COND, "random", 500, s) for s in range(1, 21)]
        mean = sum(t["received"] for t in trials) / len(trials)
        self.assertAlmostEqual(mean, S3.theory_random(COND, 500), delta=6.0)

    def test_no_ack_and_no_relay(self):
        t = S3.run_trial(COND, "random", 500, 1)
        self.assertEqual(t["tx_by_kind"], {"origin": 200})

    def test_schedule_is_reproducible_and_inside_window(self):
        a = S3.random_schedule(COND, 500, 7)
        self.assertEqual(a, S3.random_schedule(COND, 500, 7))
        self.assertNotEqual(a, S3.random_schedule(COND, 500, 8))
        self.assertEqual(len(a), 200)
        self.assertTrue(all(0 <= at <= 500 for at, _ in a))
        self.assertEqual(sum(1 for _, src in a if src == 1), 100)


class Proposed(unittest.TestCase):
    def test_same_send_times_as_random(self):
        r = S3.run_trial(COND, "random", 3000, 1)
        p = S3.run_trial(COND, "proposed", 3000, 1)
        self.assertEqual(sorted(r["send_times"]), sorted(p["send_times"]))

    def test_counts_unique_messages_only(self):
        p = S3.run_trial(COND, "proposed", 500, 1)
        self.assertLessEqual(p["received"], 200)
        self.assertEqual(len(p["arrivals"]), p["received"])
        self.assertEqual(p["arrivals"], sorted(p["arrivals"]))


class Outputs(unittest.TestCase):
    def test_summary_and_figures(self):
        cond = {**COND, "packets_per_sender": 10, "seeds": 2, "resamples": 50, "windows_sec": [20, 100]}
        trials = S3.run_all(cond)
        rows = S3.summarize(cond, trials)
        self.assertEqual(len(rows), 6)
        with tempfile.TemporaryDirectory() as d:
            made = S3.write_outputs(cond, trials, rows, d)
            self.assertEqual(len(made), 2)
            for path in made + [os.path.join(d, "summary.csv"), os.path.join(d, "trials.jsonl")]:
                self.assertGreater(os.path.getsize(path), 0)


if __name__ == "__main__":
    unittest.main()
