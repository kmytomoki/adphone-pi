# -*- coding: utf-8 -*-
"""実験用ノード（tools/exp_node.py, P0-4）・設定（tools/exp_common.py）・暫定の集計（tools/exp_summary.py）。

偽の無線（決めたリンクだけ届く・一時的に切れる）と偽の時計で、3〜4 台の ExperimentNode を動かす。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_exp_node.py" -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh.config import MeshConfig  # noqa: E402
from tools.exp_common import (data_airtime, estimate_origin_airtime, make_schedule,  # noqa: E402
                              method_settings, outbox_params, parse_exp_config)
from tools.exp_node import ExperimentNode, _describe, bridge_active, main  # noqa: E402
from tools.exp_summary import summarize  # noqa: E402

_WALL0 = 1_000_000.0


def _cfg(**kw):
    base = {"run_id": "t", "run_no": 1, "method": "M2", "flows": [[1, 3]], "messages": 5,
            "mean_interval": 10, "warmup": 120, "drain": 120}
    base.update(kw)
    return parse_exp_config(base)


# ─── 偽の無線 ────────────────────────────────────────────────────────────────
class _Hub:
    def __init__(self, links):
        self.links = {frozenset(l) for l in links}
        self.blocked: set[frozenset] = set()
        self.ports: dict[int, "_Port"] = {}

    def busy(self) -> bool:
        return any(p.inbox for p in self.ports.values())


class _Port:
    def __init__(self, hub: _Hub, address: int):
        self.hub, self.address = hub, address
        self.inbox: deque[bytes] = deque()
        hub.ports[address] = self

    def send(self, pkt):
        for a, p in self.hub.ports.items():
            link = frozenset((self.address, a))
            if p is not self and link in self.hub.links and link not in self.hub.blocked:
                p.inbox.append(pkt)

    def recv(self, timeout):
        return self.inbox.popleft() if self.inbox else None

    @property
    def last_rssi(self):
        return -100


class _Lab:
    """偽の無線と時計の上の ExperimentNode 一式。"""

    def __init__(self, test, cfg, nodes, links):
        self.dir = tempfile.mkdtemp()
        test.addCleanup(self.cleanup)
        self.cfg = cfg
        self.clock = [0.0]
        self.hub = _Hub(links)
        self.nodes: dict[int, ExperimentNode] = {}
        self.retired: list[ExperimentNode] = []
        self.events: list[tuple[float, object]] = []
        for a in nodes:
            self.start(a)

    def mc(self, a):
        return MeshConfig(address=a, state_dir=os.path.join(self.dir, "state-{}".format(a)),
                          group_key=bytes(range(32)), announce_interval=900.0)

    def start(self, a):
        en = ExperimentNode(_Port(self.hub, a), self.cfg, self.mc(a), os.path.join(self.dir, "log"),
                            clock=lambda: self.clock[0], wall=lambda: _WALL0 + self.clock[0])
        self.nodes[a] = en
        en.start()
        return en

    def kill(self, a):
        """電源断と同じ（ログも Store も閉じない）。"""
        en = self.nodes.pop(a)
        self.hub.ports.pop(a)
        self.retired.append(en)

    def at(self, t, fn):
        self.events.append((t, fn))
        self.events.sort(key=lambda e: e[0])

    def run(self, until):
        while self.clock[0] < until:
            while self.events and self.events[0][0] <= self.clock[0]:
                self.events.pop(0)[1]()
            for en in list(self.nodes.values()):
                en.node.poll(0)
            if self.hub.busy():
                self.clock[0] += 0.001
                continue
            nxt = [en.node._timers[0][0] for en in self.nodes.values() if en.node._timers]
            nxt += [e[0] for e in self.events]
            self.clock[0] = max(self.clock[0] + 0.001, min(nxt + [until]))
            if all(en.finished for en in self.nodes.values()) and not self.events:
                break

    @property
    def run_dir(self):
        return os.path.join(self.dir, "log", self.cfg.run_id)

    def lines(self, a):
        with open(os.path.join(self.run_dir, "{}.jsonl".format(a)), encoding="utf-8") as f:
            return [json.loads(l) for l in f]

    def cleanup(self):
        for en in list(self.nodes.values()) + self.retired:
            with contextlib.suppress(Exception):
                en.explog._f.close()
            if en.gateway is not None:
                with contextlib.suppress(Exception):
                    en.gateway.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


LINE3 = [(1, 2), (2, 3)]
DIAMOND4 = [(1, 2), (1, 3), (2, 4), (3, 4)]


# ─── 設定・方式・スケジュール ─────────────────────────────────────────────────
class ConfigTest(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            _cfg(method="M9")
        with self.assertRaises(ValueError):
            _cfg(flows=[])
        with self.assertRaises(ValueError):
            _cfg(flows=[[1, 1]])
        with self.assertRaises(ValueError):
            _cfg(payload_len=9)
        with self.assertRaises(ValueError):
            _cfg(method="M1")                    # relays がない
        with self.assertRaises(ValueError):
            _cfg(colour="blue")
        with self.assertRaises(ValueError):
            _cfg(outbox={"retry_bse": 1})

    def test_examples_load(self):
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "examples")
        for name in sorted(os.listdir(d)):
            with self.subTest(name):
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    parse_exp_config(json.load(f))

    def test_method_settings(self):
        self.assertEqual(method_settings(_cfg(method="M0"), 2)["hop_limit"], 0)
        m1 = _cfg(method="M1", relays=[2])
        self.assertEqual((method_settings(m1, 2)["role"], method_settings(m1, 3)["role"]),
                         ("ROUTER", "CLIENT_MUTE"))
        self.assertEqual(method_settings(_cfg(method="M2"), 2)["routing"], "flood")
        self.assertEqual(method_settings(_cfg(method="M3"), 1)["store_forward"], "noretry")
        self.assertEqual(method_settings(_cfg(method="M4"), 1)["store_forward"], "on")
        self.assertGreater(outbox_params(_cfg(method="M3"), "noretry")["retry_base"], 1e12)

    def test_schedule_does_not_depend_on_method(self):
        a = make_schedule(_cfg(method="M2", flows=[[1, 3], [3, 1]], messages=30))
        b = make_schedule(_cfg(method="M4", flows=[[1, 3], [3, 1]], messages=30))
        self.assertEqual(a, b)
        self.assertNotEqual(a, make_schedule(_cfg(flows=[[1, 3], [3, 1]], messages=30, schedule_seed=2)))
        self.assertEqual({s.src for s in a}, {1, 3})
        self.assertEqual([s.seq for s in a], list(range(30)))
        self.assertTrue(all(x.offset < y.offset for x, y in zip(a, a[1:])))

    def test_airtime_estimate_and_warning(self):
        cfg = _cfg(mean_interval=1.0, messages=200)
        est = estimate_origin_airtime(cfg, 1)
        self.assertAlmostEqual(est, 200 / make_schedule(cfg)[-1].offset * 3600 * data_airtime(30))
        self.assertEqual(estimate_origin_airtime(cfg, 2), 0.0)
        self.assertTrue(any("警告" in l for l in _describe(cfg, 1, 7, 125_000, 360.0)))
        self.assertFalse(any("警告" in l for l in _describe(_cfg(), 1, 7, 125_000, 360.0)))


# ─── 偽の無線で動かす ────────────────────────────────────────────────────────
class ExperimentRunTest(unittest.TestCase):
    def test_m2_on_line_delivers_and_logs(self):
        lab = _Lab(self, _cfg(method="M2"), [1, 2, 3], LINE3)
        lab.run(2000)
        self.assertTrue(all(en.finished for en in lab.nodes.values()))
        s = summarize(lab.run_dir)
        self.assertEqual(s["flows"]["1->3"]["pdr"], 1.0)
        self.assertEqual(s["flows"]["1->3"]["duplicates"], 0)
        self.assertEqual(s["warnings"], [])
        self.assertTrue(all(r["complete"] for r in s["ready"].values()))
        self.assertEqual(s["method"], "M2")
        ev = [l["event"] for l in lab.lines(1)]
        self.assertEqual(ev[0], "header")
        self.assertIn("schedule", ev)
        self.assertEqual(ev[-1], "run_end")

    def test_m0_needs_relay(self):
        lab = _Lab(self, _cfg(method="M0"), [1, 2, 3], LINE3)
        lab.run(2000)
        self.assertEqual(summarize(lab.run_dir)["flows"]["1->3"]["pdr"], 0.0)

    def test_m1_only_listed_relays_forward(self):
        lab = _Lab(self, _cfg(method="M1", relays=[2], flows=[[1, 4]]), [1, 2, 3, 4], DIAMOND4)
        lab.run(2000)
        self.assertEqual(summarize(lab.run_dir)["flows"]["1->4"]["pdr"], 1.0)
        relays = {a: sum(1 for l in lab.lines(a) if l["event"] == "tx" and l["kind"] == "relay")
                  for a in (2, 3)}
        self.assertGreater(relays[2], 0)
        self.assertEqual(relays[3], 0)             # CLIENT_MUTE は中継しない

    def _outage(self, method):
        cfg = _cfg(method=method, messages=3, drain=1500, outbox={"retry_base": 60, "retry_max": 120})
        lab = _Lab(self, cfg, [1, 2, 3], LINE3)
        cut = frozenset((2, 3))
        lab.at(120.0, lambda: lab.hub.blocked.add(cut))         # 送信の始まりから 600 秒切る
        lab.at(720.0, lambda: lab.hub.blocked.discard(cut))
        lab.run(5000)
        return lab, summarize(lab.run_dir)["flows"]["1->3"]

    def test_m4_resends_after_long_outage(self):
        lab, f = self._outage("M4")
        self.assertEqual(f["pdr"], 1.0)
        self.assertGreater(f["resends"], 0)
        ob = [l for l in lab.lines(1) if l["event"] == "outbox" and l["op"] == "update"
              and l.get("mesh_msg_id") is not None]
        self.assertGreater(len({l["mesh_msg_id"] for l in ob}), 3)   # 送り直しで msg_id が変わった
        self.assertTrue(all(l["exp_id"] for l in ob))

    def test_m3_does_not_resend(self):
        _, f = self._outage("M3")
        self.assertEqual(f["resends"], 0)
        self.assertLess(f["pdr"], 1.0)

    def test_restart_skips_past_messages_and_resends_from_store(self):
        cfg = _cfg(method="M4", messages=8, mean_interval=20, drain=1500,
                   outbox={"retry_base": 60, "retry_max": 120})
        lab = _Lab(self, cfg, [1, 2, 3], LINE3)
        sched = make_schedule(cfg)
        down_at = 120 + sched[3].offset + 0.5             # 4 件目を出した直後に止める
        up_at = 120 + sched[6].offset - 0.5              # 5・6 件目の間は止まっている
        cut = frozenset((2, 3))
        lab.at(down_at - 1.0, lambda: lab.hub.blocked.add(cut))   # 4 件目は ACK が戻らない
        lab.at(down_at, lambda: lab.kill(1))
        lab.at(up_at, lambda: lab.start(1))
        lab.at(up_at + 400, lambda: lab.hub.blocked.discard(cut))
        lab.run(6000)
        lines = lab.lines(1)
        self.assertEqual(sum(1 for l in lines if l["event"] == "header"), 2)
        skipped = [l for l in lines if l["event"] == "skipped"][0]["seqs"]
        self.assertEqual(skipped, [0, 1, 2, 3, 4, 5])
        s = summarize(lab.run_dir)
        # header ごとに seq が続いている（ANNOUNCE の警告は出てよい: 再起動の時点で 2–3 が切れている）
        self.assertEqual([w for w in s["warnings"] if "ANNOUNCE" not in w], [])
        f = s["flows"]["1->3"]
        self.assertEqual(f["submitted"], 6)                # 送らなかった 2 件は数えない（0〜3, 6, 7）
        self.assertEqual(f["pdr"], 1.0)
        self.assertGreater(f["resends"], 0)                # Store.recover() で送り直した
        self.assertIn("recover", [l["op"] for l in lines if l["event"] == "outbox"])

    def test_ready_reports_missing_peers(self):
        lab = _Lab(self, _cfg(method="M2", peers=[1, 2, 3, 9]), [1, 2, 3], LINE3)
        lab.run(2000)
        s = summarize(lab.run_dir)
        self.assertEqual(s["ready"][1], {"complete": False, "missing": [9]})
        self.assertTrue(any("9" in w for w in s["warnings"]))


# ─── 論理的なリンク遮断（P1-1） ─────────────────────────────────────────────
def _all_pairs(nodes):
    return [(a, b) for i, a in enumerate(nodes) for b in nodes[i + 1:]]


class TopologyTest(unittest.TestCase):
    """偽の無線では全員が互いに届く（机上と同じ）。トポロジは遮断表だけで作る。"""

    def test_line_by_filter(self):
        topo = {"links": [[1, 2], [2, 3]]}
        m0 = _Lab(self, _cfg(method="M0", topology=topo), [1, 2, 3], _all_pairs([1, 2, 3]))
        m0.run(2000)
        self.assertEqual(summarize(m0.run_dir)["flows"]["1->3"]["pdr"], 0.0)   # 電波は届くが論理的に切れている
        m2 = _Lab(self, _cfg(method="M2", topology=topo), [1, 2, 3], _all_pairs([1, 2, 3]))
        m2.run(2000)
        s = summarize(m2.run_dir)
        self.assertEqual(s["flows"]["1->3"]["pdr"], 1.0)
        self.assertGreater(s["dropped"]["1"].get("masked", 0), 0)
        dropped_from_3 = [l for l in m2.lines(1) if l["event"] == "rx" and l["dropped"]
                          and l["last_hop"] == 3]
        self.assertTrue(dropped_from_3)
        self.assertEqual([w for w in s["warnings"] if "捨てられずに" in w], [])
        topo_note = [l for l in m2.lines(2) if l["event"] == "topology"][0]
        self.assertEqual(topo_note["neighbors"], [1, 3])
        filt = [l for l in m2.lines(1) if l["event"] == "filter"][0]
        self.assertGreater(filt["masked"], 0)

    def test_diamond_m1_by_filter(self):
        cfg = _cfg(method="M1", relays=[2], flows=[[1, 4]], topology={"links": DIAMOND4})
        lab = _Lab(self, cfg, [1, 2, 3, 4], _all_pairs([1, 2, 3, 4]))
        lab.run(2000)
        self.assertEqual(summarize(lab.run_dir)["flows"]["1->4"]["pdr"], 1.0)
        self.assertFalse([l for l in lab.lines(3) if l["event"] == "tx" and l["kind"] == "relay"])

    def test_outage_by_filter_and_m4(self):
        topo = {"links": [[1, 2], [2, 3]],
                "outages": [{"type": "link_outage", "links": [[2, 3]], "start": 0, "duration": 600}]}
        cfg = _cfg(method="M4", messages=3, drain=1500, topology=topo,
                   outbox={"retry_base": 60, "retry_max": 120})
        lab = _Lab(self, cfg, [1, 2, 3], _all_pairs([1, 2, 3]))
        lab.run(5000)
        s = summarize(lab.run_dir)
        self.assertEqual(s["flows"]["1->3"]["pdr"], 1.0)
        self.assertGreater(s["flows"]["1->3"]["resends"], 0)
        self.assertGreater(s["dropped"]["3"].get("outage", 0), 0)
        # 2 と 3 は同じ途絶の区間を持つ（両端で捨てる）
        n2 = [l for l in lab.lines(2) if l["event"] == "topology"][0]["outages"]["3"]
        n3 = [l for l in lab.lines(3) if l["event"] == "topology"][0]["outages"]["2"]
        self.assertEqual(n2, n3)
        self.assertEqual(n2, [[_WALL0 + 120.0, _WALL0 + 720.0]])

    def test_random_outage_matches_simulator(self):
        from sim.faults import RandomLinkOutage, compile_faults
        from tools.exp_common import compile_topology
        topo = {"links": [[1, 2], [2, 3]], "seed": 7,
                "outages": [{"type": "random_link_outage", "links": "all", "mean_up": 300, "mean_down": 120}]}
        cfg = _cfg(topology=topo)
        _, a = compile_topology(cfg, 500.0, 5000.0)
        allowed = {frozenset(l) for l in topo["links"]}
        b = compile_faults([RandomLinkOutage("all", 300, 120)], [1, 2, 3],
                           lambda n: [m for m in (1, 2, 3) if m != n and frozenset((n, m)) in allowed],
                           lambda n, ex: None, base=500.0, horizon=5000.0, seed=7)
        for link in [(1, 2), (2, 3), (1, 3)]:
            self.assertEqual(a.down_spans(*link), b.down_spans(*link))
        self.assertTrue(a.down_spans(1, 2))
        self.assertEqual(a.down_spans(1, 3), [])          # トポロジにないリンクは "all" に入らない

    def test_topology_validation(self):
        with self.assertRaises(ValueError):
            _cfg(topology={"links": [[1, 1]]})
        with self.assertRaises(ValueError):
            _cfg(topology={"outages": [{"type": "node_stop", "node": 2, "at": 0}]})
        with self.assertRaises(ValueError):
            _cfg(topology={"cut_mode": "blackout"})
        with self.assertRaises(ValueError):
            _cfg(topology={"outages": [{"type": "link_outage", "links": "isolate:9", "start": 0, "duration": 1}]})
        with self.assertRaises(ValueError):
            _cfg(topology={"colour": 1})
        from tools.exp_common import topology_warnings
        self.assertTrue(topology_warnings(_cfg(topology={"links": [[1, 2]]})))
        self.assertFalse(topology_warnings(_cfg(topology={"links": [[1, 2], [2, 3]]})))
        self.assertTrue(any("途絶" in l for l in _describe(_cfg(topology={
            "links": [[1, 2], [2, 3]],
            "outages": [{"type": "link_outage", "links": "isolate:3", "start": 5, "duration": 10}]}),
            3, 7, 125_000, None)))

    def test_summary_warns_on_leak(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "3.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"node": 3, "seq": 0, "t_wall": 0, "event": "header",
                                    "exp_config": {"topology": {"links": [[1, 2], [2, 3]]}}}) + "\n")
                f.write(json.dumps({"node": 3, "seq": 1, "t_wall": 0, "event": "rx", "dropped": False,
                                    "last_hop": 1}) + "\n")
            s = summarize(d)
        self.assertTrue(any("捨てられずに" in w for w in s["warnings"]))


# ─── CLI・安全策・集計 ───────────────────────────────────────────────────────
class CliTest(unittest.TestCase):
    def _write(self, d, **kw):
        path = os.path.join(d, "cfg.json")
        data = {"run_id": "c", "run_no": 1, "method": "M2", "flows": [[1, 3]], "messages": 3}
        data.update(kw)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def test_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = main(["--config", self._write(d), "--dry-run", "--address", "1"],
                          bridge_check=lambda: self.fail("dry-run でブリッジを確かめない"))
        self.assertEqual(rc, 0)
        self.assertIn("seq=  0", out.getvalue())
        self.assertIn("routing=flood", out.getvalue())

    def test_refuses_when_bridge_is_running(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertLogs("exp_node", level="ERROR"):
                rc = main(["--config", self._write(d), "--log-dir", d], bridge_check=lambda: True)
        self.assertEqual(rc, 2)

    def test_bridge_active(self):
        self.assertTrue(bridge_active(lambda *a, **k: subprocess.CompletedProcess(a, 0)))
        self.assertFalse(bridge_active(lambda *a, **k: subprocess.CompletedProcess(a, 3)))

        def missing(*a, **k):
            raise FileNotFoundError("systemctl")
        self.assertFalse(bridge_active(missing))

    def test_summary_detects_seq_gap(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "1.jsonl"), "w", encoding="utf-8") as f:
                for seq in (0, 1, 3):
                    f.write(json.dumps({"node": 1, "seq": seq, "t_wall": 0.0,
                                        "event": "header" if seq == 0 else "tx", "kind": "origin"}) + "\n")
                f.write('{"node": 1, "seq": 4, "event": "tx"')        # 電源断で途中まで書かれた行
            s = summarize(d)
        self.assertEqual(len(s["warnings"]), 2)


if __name__ == "__main__":
    unittest.main()
