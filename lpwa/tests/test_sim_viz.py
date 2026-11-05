# -*- coding: utf-8 -*-
"""シミュレータの可視化（sim/viz）のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_sim_viz.py" -v

いちばん大事なのは、記録を付けてもシミュレーションの結果が変わらないこと
（画面で見ているものが、実験で測っているものと同じであること）。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sim import scenarios  # noqa: E402
from sim.defaults import router_params  # noqa: E402
from sim.faults import LinkOutage, NodeStop  # noqa: E402
from sim.metrics import BROADCAST_ADDR  # noqa: E402
from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402
from sim.viz.server import App, make_handler  # noqa: E402
from sim.viz.session import ActionError, LiveSession  # noqa: E402
from sim.viz.trace import TracingSimulator, describe_packet  # noqa: E402


def _kinds(session, kind):
    return [e for e in session.trace.events if e["k"] == kind]


class TracingIsTransparent(unittest.TestCase):
    """TracingSimulator に差し替えても run_scenario の結果が 1 つも変わらない。"""

    def _both(self, scenario, router, **kw):
        kw.setdefault("seed", 3)
        rp = router_params(router)
        plain = run_scenario(SCENARIOS[scenario], router=router, router_params=rp, **kw)
        with mock.patch.object(scenarios, "Simulator", TracingSimulator):
            traced = run_scenario(SCENARIOS[scenario], router=router, router_params=router_params(router), **kw)
        return plain, traced

    def test_results_match(self):
        cases = [
            ("line3", "managed_v2", {}),
            ("diamond4", "routed_v2", {}),
            ("random20", "routed_v2", {"messages": 15}),
            ("grid9", "flood_v1", {"messages": 15}),
            ("diamond4", "routed_v2", {"store_forward": "on", "drain": 900.0,
                                       "faults": [LinkOutage("isolate:4", 30.0, 400.0)]}),
            ("diamond4", "managed_v2", {"faults": [NodeStop("central", 60.0, 120.0)]}),
        ]
        for scenario, router, kw in cases:
            with self.subTest(scenario=scenario, router=router, kw=sorted(kw)):
                plain, traced = self._both(scenario, router, **kw)
                self.assertEqual(json.dumps(plain, sort_keys=True, default=str),
                                 json.dumps(traced, sort_keys=True, default=str))


class Trace(unittest.TestCase):
    def test_tx_and_outcome_are_recorded(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.advance(120.0)
        s.send(1, 3)
        s.advance(160.0)
        self.assertEqual(len(_kinds(s, "send")), 1)
        data = [e for e in _kinds(s, "tx") if e["kind"] == "origin"]
        self.assertEqual(len(data), 1)
        ends = {e["id"]: e for e in _kinds(s, "txe")}
        end = ends[data[0]["id"]]
        self.assertAlmostEqual(end["t"], data[0]["end"])
        self.assertEqual(data[0]["pkt"]["type"], "DATA")
        self.assertEqual(data[0]["pkt"]["dest"], 3)
        self.assertEqual([e["exp"] for e in _kinds(s, "deliver") if e["node"] == 3], [[0, 1, 0]])
        # イベントは時刻順
        times = [e["t"] for e in s.trace.events]
        self.assertEqual(times, sorted(times))

    def test_describe_v1_packet(self):
        s = LiveSession({"preset": "line3", "method": "v1"})
        s.advance(5.0)
        s.send(1, 3)
        s.advance(10.0)
        pkt = [e for e in _kinds(s, "tx") if e["kind"] == "origin"][0]["pkt"]
        self.assertEqual(pkt["format"], "v1")
        self.assertEqual((pkt["src"], pkt["dest"]), (1, 3))

    def test_describe_garbage(self):
        self.assertEqual(describe_packet(b"\x01")["format"], "unknown")

    def test_decision_events(self):
        # M2 のダイヤモンドでは、片方の中継を聞いたらもう片方が取りやめることがある
        s = LiveSession({"preset": "ladder6", "method": "M2"})
        s.advance(120.0)
        for _ in range(5):
            s.send(1, 6)
            s.advance(s.now + 30.0)
        stats = {e["stat"] for e in _kinds(s, "decision")}
        self.assertTrue(stats & {"relay_cancelled", "duplicates"}, stats)


class Actions(unittest.TestCase):
    def test_stop_node_blocks_relay_and_start_recovers(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.advance(120.0)
        s.stop_node(2)
        s.send(1, 3)
        s.advance(160.0)
        self.assertEqual(_kinds(s, "deliver"), [])
        s.start_node(2)
        self.assertTrue(s.sim.nodes[2].alive)
        s.send(1, 3)
        s.advance(200.0)
        self.assertEqual([e["node"] for e in _kinds(s, "deliver")], [3])
        self.assertEqual([e["state"] for e in _kinds(s, "node")], ["stop", "start"])

    def test_cannot_send_from_stopped_node(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.stop_node(1)
        with self.assertRaises(ActionError):
            s.send(1, 3)

    def test_cut_and_restore_link(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.advance(120.0)
        s.cut_link(2, 3)
        s.send(1, 3)
        s.advance(160.0)
        self.assertEqual(_kinds(s, "deliver"), [])
        reasons = [r["why"] for e in _kinds(s, "txe") for r in e["rx"] if r["n"] == 3]
        self.assertIn("outage", reasons)
        s.restore_link(2, 3)
        s.send(1, 3)
        s.advance(200.0)
        self.assertEqual([e["node"] for e in _kinds(s, "deliver")], [3])
        self.assertFalse(s.link_is_cut(2, 3))

    def test_timed_outage_restores_itself(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.cut_link(2, 3, duration=50.0)
        self.assertTrue(s.link_is_cut(2, 3))
        s.advance(60.0)
        self.assertFalse(s.link_is_cut(2, 3))

    def test_store_forward_delivers_after_isolation(self):
        """M3 はあきらめ、M4 は途絶の後に送信箱から送り直して届く（H2 と同じ筋書き）。"""
        delivered = {}
        for method in ("M3", "M4"):
            s = LiveSession({"preset": "diamond4", "method": method, "retry_base": 60.0})
            s.advance(120.0)
            s.isolate(4)
            s.send(1, 4)
            s.advance(620.0)
            s.rejoin(4)
            s.advance(1500.0)
            delivered[method] = [e["node"] for e in _kinds(s, "deliver") if e["exp"] == [0, 1, 0]]
            if method == "M4":
                self.assertTrue(_kinds(s, "resend"))
        self.assertEqual(delivered, {"M3": [], "M4": [4]})

    def test_move_changes_rssi_and_keeps_shadowing(self):
        s = LiveSession({"preset": "grid9", "method": "M2", "seed": 2})
        m = s.sim.medium
        p = s.params
        x, y = m.positions[1]
        old = m.mean_rssi(1, 2)
        s.move_node(1, x - 1000.0, y)
        self.assertLess(m.mean_rssi(1, 2), old)
        self.assertEqual(m.mean_rssi(1, 2), m.mean_rssi(2, 1))
        s.move_node(1, x, y)
        self.assertAlmostEqual(m.mean_rssi(1, 2), old, places=6)
        self.assertGreater(p.nominal_range_m(0.0), 0)

    def test_wire_starts_from_reachable_links(self):
        s = LiveSession({"preset": "line5", "method": "M2"})
        before = {frozenset((l["a"], l["b"])) for l in s.snapshot()["links"]}
        self.assertFalse(s.snapshot()["wired"])
        s.toggle_wire(1, 2)
        snap = s.snapshot()
        self.assertTrue(snap["wired"])
        self.assertNotIn((1, 2), {(l["a"], l["b"]) for l in snap["links"]})
        self.assertEqual({frozenset((l["a"], l["b"])) for l in snap["links"]},
                         {x for x in s.sim.medium.mask} & before)
        s.toggle_wire(1, 2)
        self.assertIn((1, 2), {(l["a"], l["b"]) for l in s.snapshot()["links"]})
        s.clear_wires()
        self.assertFalse(s.snapshot()["wired"])

    def test_role_change_survives_restart(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        s.set_role(2, "CLIENT_MUTE")
        s.advance(120.0)
        s.send(1, 3)
        s.advance(160.0)
        self.assertEqual(_kinds(s, "deliver"), [])
        s.stop_node(2)
        s.start_node(2)
        self.assertEqual(s.sim.nodes[2].router.role, "CLIENT_MUTE")

    def test_flood_v1_has_no_roles(self):
        s = LiveSession({"preset": "line3", "method": "v1"})
        with self.assertRaises(ActionError):
            s.set_role(2, "ROUTER")

    def test_broadcast(self):
        s = LiveSession({"preset": "line3", "method": "M3"})
        s.advance(120.0)
        s.send(1, BROADCAST_ADDR)
        s.advance(160.0)
        self.assertEqual(sorted(e["node"] for e in _kinds(s, "deliver")), [2, 3])

    def test_traffic_on_off(self):
        s = LiveSession({"preset": "diamond4", "method": "M3"})
        s.set_traffic(True, 5.0)
        s.advance(100.0)
        n = len(_kinds(s, "send"))
        self.assertGreater(n, 5)
        s.set_traffic(False)
        s.advance(200.0)
        self.assertEqual(len(_kinds(s, "send")), n)

    def test_step_stops_at_next_event(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        before = len(s.trace)
        s.step()
        self.assertGreater(len(s.trace), before)
        self.assertEqual(s.now, s.trace.events[-1]["t"])

    def test_session_matches_run_scenario_layout(self):
        s = LiveSession({"preset": "random20", "method": "M2", "seed": 7})
        self.assertEqual(len(s.sim.nodes), 20)
        again = LiveSession({"preset": "random20", "method": "M2", "seed": 7})
        self.assertEqual(s.sim.medium.positions, again.sim.medium.positions)

    def test_rebuild_with_custom_positions(self):
        s = LiveSession({"preset": "line3", "method": "M2"})
        cfg = s.snapshot()["config"]
        cfg["positions"]["9"] = [50.0, 50.0]
        rebuilt = LiveSession(json.loads(json.dumps(cfg)))
        self.assertIn(9, rebuilt.sim.nodes)
        del cfg["positions"]["2"]
        cfg["roles"] = {"2": "ROUTER"}
        rebuilt = LiveSession(cfg)
        self.assertNotIn(2, rebuilt.sim.nodes)

    def test_node_detail_is_json(self):
        for method in ("v1", "M2", "M4"):
            s = LiveSession({"preset": "diamond4", "method": method})
            s.advance(100.0)
            s.send(1, 4)
            s.advance(140.0)
            json.dumps(s.node_detail(1), allow_nan=False)
            json.dumps(s.snapshot(), allow_nan=False)
            json.dumps(s.trace.events, allow_nan=False)


class Server(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App()))
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def _post(self, path, body, headers=None):
        req = urllib.request.Request("http://127.0.0.1:{}{}".format(self.port, path),
                                     data=json.dumps(body).encode(), headers=headers or {})
        with urllib.request.urlopen(req) as r:
            return json.load(r)

    def test_flow(self):
        started = self._post("/api/session", {"preset": "diamond4", "method": "M4"})
        self.assertEqual(len(started["snapshot"]["nodes"]), 4)
        self._post("/api/advance", {"until": 100.0, "cursor": 0})
        self._post("/api/action", {"op": "send", "src": 1, "dest": 4})
        out = self._post("/api/advance", {"until": 130.0, "cursor": 0})
        self.assertEqual(out["t"], 130.0)
        self.assertIn(4, [e["node"] for e in out["events"] if e["k"] == "deliver"])

    def test_idle_connection_does_not_block(self):
        """ブラウザが先に開いて何も送らない接続があっても、ほかのリクエストは止まらない。"""
        idle = socket.create_connection(("127.0.0.1", self.port))
        try:
            with urllib.request.urlopen("http://127.0.0.1:{}/api/meta".format(self.port), timeout=5) as r:
                self.assertIn("presets", json.load(r))
        finally:
            idle.close()

    def test_sqlite_works_across_requests(self):
        """送信箱の SQLite は作ったスレッドでしか使えないので、作業スレッドで動いていることを確かめる。"""
        self._post("/api/session", {"preset": "line3", "method": "M4"})
        self._post("/api/action", {"op": "send", "src": 1, "dest": 3})
        self._post("/api/advance", {"until": 60.0})
        with urllib.request.urlopen("http://127.0.0.1:{}/api/node?addr=1".format(self.port)) as r:
            self.assertEqual(len(json.load(r)["outbox"]), 1)

    def test_error_is_readable(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._post("/api/action", {"op": "stop", "addr": 99})
        self.assertIn("ノード 99", json.load(cm.exception)["error"])

    def test_rejects_other_hosts(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._post("/api/action", {"op": "stop", "addr": 1}, {"Host": "evil.example"})
        self.assertEqual(cm.exception.code, 403)

    def test_no_path_traversal(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen("http://127.0.0.1:{}/..%2f..%2fserver.py".format(self.port))
        self.assertEqual(cm.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen("http://127.0.0.1:{}/../server.py".format(self.port))
        self.assertEqual(cm.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
