# -*- coding: utf-8 -*-
"""分析スクリプト（analysis/, P1-4）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_analysis.py" -v

1. 手で作った小さなログで、指標が手計算と一致する
2. シミュレータの --event-log・--messages-out から出した指標が、シミュレータの集計（Metrics）と一致する
3. 実機の実験用ノードの形式（偽の無線）を読める
4. 統計の関数が既知の値を返す
5. レポート（CSV・Markdown・manifest・図）ができる
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from analysis import stats as S  # noqa: E402
from analysis.load import find_runs, load_messages_jsonl, load_run  # noqa: E402
from analysis.metrics import run_metrics  # noqa: E402
from analysis.report import run_report  # noqa: E402

HAS_MPL = importlib.util.find_spec("matplotlib") is not None


def _close(a, b, tol=1e-9):
    return (a is None and b is None) or (a is not None and b is not None and abs(a - b) <= tol)


# ─── 1. 手計算との一致 ────────────────────────────────────────────────────────
def _ev(node, seq, t, event, **kw):
    return json.dumps({"v": 1, "run_id": "hand", "node": node, "seq": seq, "t_wall": t, "t_mono": t,
                       "event": event, **kw})


def _tx(node, seq, t, kind, key_msg_id, msg_id, air=0.1, key_src=1, src=1, attempt=0):
    return _ev(node, seq, t, "tx", kind=kind, key_src=key_src, key_msg_id=key_msg_id, src=src,
               msg_id=msg_id, frag=0, attempt=attempt, len=50, airtime_est=air)


def write_hand_run(d):
    """送信元 1 → 宛先 3 に 2 件。2 件目は区間の再送 1 回・送信箱の送り直し 1 回・重複 1 回。"""
    os.makedirs(d, exist_ok=True)
    n1 = [_ev(1, 0, 0, "header", condition="H", program="exp_node", method="M4"),
          _ev(1, 1, 0, "faults", base=0, end=1000, fault_start=15),
          _ev(1, 2, 10, "submit", exp_id=[1, 1, 0], dest=3, key_src=1, key_msg_id=100, resend=False),
          _tx(1, 3, 10, "origin", 100, 100),
          _ev(1, 4, 11, "router_event", name="delivered", info={"msg_id": 100, "dest": 3}),
          _ev(1, 5, 20, "submit", exp_id=[1, 1, 1], dest=3, key_src=1, key_msg_id=101, resend=False),
          _tx(1, 6, 20, "origin", 101, 101),
          _tx(1, 7, 21, "origin", 101, 101),                          # 同じパケットをもう一度 = 区間の再送
          _ev(1, 8, 400, "submit", exp_id=[1, 1, 1], dest=3, key_src=1, key_msg_id=102, resend=True),
          _tx(1, 9, 400, "origin", 102, 102),
          _tx(1, 10, 500, "announce", 999, 999, air=0.2)]              # どのメッセージにも結びつかない
    n3 = [_ev(3, 0, 0, "header", condition="H", program="exp_node", method="M4"),
          _ev(3, 1, 12, "deliver", src=1, dest=3, msg_id=100, exp_id=[1, 1, 0], len=30),
          _ev(3, 2, 30, "rx", dropped=True, cut="outage", src=1, msg_id=101, last_hop=1),
          _ev(3, 3, 405, "deliver", src=1, dest=3, msg_id=102, exp_id=[1, 1, 1], len=30),
          _ev(3, 4, 406, "deliver", src=1, dest=3, msg_id=103, exp_id=[1, 1, 1], len=30)]
    for node, lines in ((1, n1), (3, n3)):
        with open(os.path.join(d, "{}.jsonl".format(node)), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


class HandMadeTest(unittest.TestCase):
    def test_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            write_hand_run(os.path.join(d, "hand"))
            run = load_run(os.path.join(d, "hand"))
        m = run_metrics(run, taus=(30.0, 600.0))
        self.assertEqual((m["condition"], m["unicast_count"], m["unicast_delivered"]), ("H", 2, 2))
        self.assertEqual(m["unicast_delivery"], 1.0)
        self.assertEqual(m["unicast_delivery_by_tau"], {"30": 0.5, "600": 1.0})   # 遅延 2 秒と 385 秒
        self.assertEqual((m["latency_median"], m["latency_max"]), (193.5, 385.0))
        self.assertEqual(m["dup_app_rate"], 0.5)                     # 届いた 2 件に重複 1 回
        self.assertEqual(m["tx_per_delivered"], 2.0)                 # origin 4 回 / 2 件
        self.assertAlmostEqual(m["airtime_per_delivered"], 0.2)
        self.assertEqual(m["hop_retry_per_unicast"], 0.5)
        self.assertEqual(m["resend_per_unicast"], 0.5)
        self.assertEqual((m["control_tx"], m["control_airtime"]), (1, 0.2))
        self.assertEqual((m["unicast_delivery_pre_fault"], m["unicast_delivery_post_fault"]), (1.0, 1.0))
        self.assertEqual(m["_counts"]["pre_fault"], {"n": 1, "delivered": 1})
        self.assertEqual((m["rtt_p50"], m["rtt_count"]), (1.0, 1))
        self.assertEqual(m["dropped"], {"3": {"outage": 1}})
        self.assertEqual(m["warnings"], [])
        self.assertAlmostEqual(m["max_airtime_per_hour"], 0.6 / 1000 * 3600)   # ノード 1: 0.4 + 0.2

    def test_seq_gap_is_warned(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = os.path.join(d, "r")
            write_hand_run(run_dir)
            with open(os.path.join(run_dir, "3.jsonl"), "a", encoding="utf-8") as f:
                f.write(_ev(3, 9, 500, "rx") + "\n" + '{"broken')
            m = run_metrics(load_run(run_dir))
        self.assertEqual(len(m["warnings"]), 2)


# ─── 2. シミュレータの集計との一致 ──────────────────────────────────────────
_SAME = ["unicast_count", "unicast_delivery", "dup_app_rate", "tx_per_delivered", "airtime_per_delivered",
         "unicast_delivery_pre_fault", "unicast_delivery_post_fault", "latency_p50", "latency_p95",
         "max_airtime_per_hour"]


class SimConsistencyTest(unittest.TestCase):
    def _cli(self, d, name, extra):
        from sim.__main__ import main
        ev, mo, js = os.path.join(d, "ev-" + name), os.path.join(d, name + ".jsonl"), os.path.join(d, name + ".json")
        with contextlib.redirect_stdout(io.StringIO()):
            main(extra + ["--seeds", "2", "--event-log", ev, "--messages-out", mo, "--json", js,
                          "--condition", name])
        with open(js, encoding="utf-8") as f:
            results = {r["seed"]: r for r in json.load(f)["results"]}
        return ev, mo, results

    def _check(self, name, extra):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        ev, mo, results = self._cli(d, name, extra)
        from_ev = {r.header["seed"]: run_metrics(r) for r in find_runs([ev])}
        from_mo = {int(r.run_id.rsplit("-s", 1)[1]): run_metrics(r) for r in load_messages_jsonl(mo)}
        self.assertEqual(set(from_ev), set(results))
        for seed, want in results.items():
            for src, got in (("event-log", from_ev[seed]), ("messages-out", from_mo[seed])):
                self.assertEqual(got["condition"], name)
                for k in _SAME:
                    self.assertTrue(_close(got[k], want[k]), "{} seed={} {} {}: {} != {}".format(
                        name, seed, src, k, got[k], want[k]))
                for t, v in want["unicast_delivery_by_tau"].items():
                    self.assertTrue(_close(got["unicast_delivery_by_tau"][t], v), (name, src, t))

    def test_store_forward_with_outage(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        f = os.path.join(d, "f.json")
        with open(f, "w", encoding="utf-8") as fh:
            json.dump([{"type": "link_outage", "links": "isolate:4", "start": 60, "duration": 600}], fh)
        self._check("sf-on", ["--router", "routed_v2", "--scenario", "diamond4", "--store-forward", "on",
                              "--drain", "1800", "--faults", f])

    def test_managed_flood(self):
        self._check("flood", ["--router", "managed_v2", "--scenario", "line3"])

    def test_routed_random20_prekeyed(self):
        self._check("r20", ["--router", "routed_v2", "--scenario", "random20", "--prekeyed"])


# ─── 3. 実機の形式（偽の無線の実験用ノード） ────────────────────────────────
class RealFormatTest(unittest.TestCase):
    def test_exp_node_logs(self):
        from test_exp_node import LINE3, _cfg, _Lab
        from tools.exp_summary import summarize
        for method, has_rtt in (("M3", True), ("M2", False)):
            with self.subTest(method):
                lab = _Lab(self, _cfg(method=method, condition="real-" + method), [1, 2, 3], LINE3)
                lab.run(2000)
                run = load_run(lab.run_dir)
                m = run_metrics(run)
                self.assertEqual((run.condition, run.source), ("real-" + method, "exp_node"))
                self.assertEqual(m["unicast_delivery"], summarize(lab.run_dir)["flows"]["1->3"]["pdr"])
                self.assertEqual(m["unicast_count"], 5)
                self.assertEqual(m["rtt_count"] > 0, has_rtt)
                self.assertIsNotNone(run.base)


# ─── 4. 統計 ─────────────────────────────────────────────────────────────────
class StatsTest(unittest.TestCase):
    def test_wilson(self):
        lo, hi = S.wilson(8, 10)
        self.assertAlmostEqual(lo, 0.4902, places=3)
        self.assertAlmostEqual(hi, 0.9433, places=3)
        self.assertEqual(S.wilson(0, 0), (None, None))

    def test_bootstrap(self):
        xs = [0.8, 0.9, 1.0, 0.95, 0.85] * 4
        mean = lambda v: sum(v) / len(v)  # noqa: E731
        a = S.cluster_bootstrap(xs, mean, n=2000, seed=1)
        b = S.cluster_bootstrap(xs, mean, n=2000, seed=1)
        self.assertEqual(a, b)
        self.assertTrue(a.lo <= a.value <= a.hi)
        self.assertEqual(a.n, 20)
        self.assertEqual(S.cluster_bootstrap([], mean).value, None)

    def test_diff_ratio_equivalence(self):
        mean = lambda v: sum(v) / len(v)  # noqa: E731
        low, high = [0.80, 0.82, 0.78, 0.81] * 5, [0.95, 0.97, 0.96, 0.94] * 5
        d = S.diff_bootstrap(low, high, mean, n=2000)
        self.assertGreater(d.lo, 0)
        self.assertEqual(S.equivalence(d, 0.03), "different")
        same = S.diff_bootstrap(high, list(reversed(high)), mean, n=2000)
        self.assertTrue(same.lo <= 0 <= same.hi)
        self.assertEqual(S.equivalence(same, 0.03), "equivalent")
        self.assertEqual(S.equivalence(S.Estimate(0.0, -0.05, 0.02, 5), 0.03), "inconclusive")
        r = S.ratio_bootstrap([1.0, 1.1, 0.9] * 4, [2.0, 2.2, 1.8] * 4, mean, n=2000)
        self.assertAlmostEqual(r.value, 2.0)
        self.assertGreater(r.lo, 1.2)
        self.assertLess(S.permutation_p(low, high, n=2000), 0.01)

    def test_holm_and_sample_size(self):
        self.assertEqual(S.holm([0.01, 0.04, 0.03, None]), [0.03, 0.06, 0.06, None])
        n = S.sample_size(0.85, 0.95, per_run=20, rho=0.05)
        self.assertAlmostEqual(n["n_messages_independent"], 137.36, places=1)   # experiment_plan.md §7.3
        self.assertAlmostEqual(n["deff"], 1.95)
        self.assertEqual(n["n_runs"], 14)


# ─── 5. レポート ─────────────────────────────────────────────────────────────
class ReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        from sim.__main__ import main
        self.inputs = []
        for name, extra in (("A", ["--router", "managed_v2"]), ("B", ["--router", "routed_v2"])):
            mo = os.path.join(self.dir, name + ".jsonl")
            with contextlib.redirect_stdout(io.StringIO()):
                main(extra + ["--scenario", "diamond4", "--seeds", "3", "--condition", name, "--messages-out", mo])
            self.inputs.append(mo)
        write_hand_run(os.path.join(self.dir, "logs", "hand"))     # 親フォルダから試行を探す
        self.inputs.append(os.path.join(self.dir, "logs"))

    def test_outputs(self):
        out = os.path.join(self.dir, "out")
        res = run_report(self.inputs, out, compares=[("A", "B")], resamples=300, args={"test": True})
        for name in ("runs.csv", "messages.csv", "summary.csv", "summary.md", "compare.csv", "manifest.json"):
            self.assertTrue(os.path.exists(os.path.join(out, name)), name)
        self.assertEqual([r["condition"] for r in res["summary"]], ["A", "B", "H"])
        self.assertEqual([r["runs"] for r in res["summary"]], [3, 3, 1])
        self.assertTrue(all(r["few_runs"] for r in res["summary"]))
        c = res["compare"][0]
        self.assertIn(c["pdr_equivalence"], ("equivalent", "different", "inconclusive"))
        self.assertIsNotNone(c["pdr_p_holm"])
        with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(len(man["inputs"]), 4)              # messages-out 2 個 + 手作りの 2 ノード
        self.assertTrue(all(len(h) == 64 for h in man["inputs"].values()))
        with open(os.path.join(out, "summary.md"), encoding="utf-8") as f:
            md = f.read()
        self.assertIn("| A |", md)
        self.assertIn("試行が少ない", md)

    def test_same_seed_same_result(self):
        a = run_report(self.inputs, os.path.join(self.dir, "o1"), resamples=200, seed=5)
        b = run_report(self.inputs, os.path.join(self.dir, "o2"), resamples=200, seed=5)
        self.assertEqual(a["summary"], b["summary"])

    def test_unknown_compare(self):
        with self.assertRaises(SystemExit):
            run_report(self.inputs, os.path.join(self.dir, "o3"), compares=[("A", "Z")], resamples=50)

    @unittest.skipUnless(HAS_MPL, "matplotlib がない")
    def test_figures(self):
        out = os.path.join(self.dir, "fig")
        res = run_report(self.inputs, out, resamples=100, figures=True)
        names = {os.path.basename(p) for p in res["manifest"]["figures"]}
        self.assertTrue({"pdr_by_condition.png", "pdr_tau.png", "latency_ecdf.png", "tradeoff.png"} <= names)
        self.assertTrue(all(os.path.getsize(p) > 1000 for p in res["manifest"]["figures"]))

    def test_cli(self):
        from analysis.report import main
        out = os.path.join(self.dir, "cli")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = main(self.inputs + ["--out", out, "--resamples", "50", "--compare", "A:B"])
        self.assertEqual(rc, 0)
        self.assertIn("条件 3 個", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
