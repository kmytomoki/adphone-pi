# -*- coding: utf-8 -*-
"""電波の使用量メーター・生存の確認（③）・重複の排除（R2）・回復で送り直し（R1）のテスト。

docs/research/node_presence_and_airtime_meter.md §2.1 ③・§3、
docs/research/routing_revision_proposals.md R1・R2

    cd Raspberry/lpwa && python3 -m unittest tests.test_meter_presence -v
"""
from __future__ import annotations

import configparser
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import bleproto as B  # noqa: E402
from mesh.airtime_cap import USES, AirtimeLog  # noqa: E402
from mesh.config import load_mesh_config  # noqa: E402
from mesh.core import Delivery  # noqa: E402
from mesh.gateway import MeshGateway, hello_payload, unwrap_app_mid, wrap_app_mid  # noqa: E402
from mesh.reliable import ReliableRouter  # noqa: E402
from mesh.store import Store  # noqa: E402
from sim.engine import Simulator  # noqa: E402
from sim.radio import RadioParams  # noqa: E402
from sim.scenarios import line  # noqa: E402

GROUP_KEY = bytes(range(32))


class _Phone:
    def __init__(self, stream: int):
        self.stream = stream
        self.frames: list[B.Frame] = []
        self._r = B.Reassembler()

    def on_notify(self, chunk: bytes) -> None:
        got = self._r.add(chunk, 0)
        if got:
            self.frames.append(B.Frame.decode(got[1]))

    def write(self, gw: MeshGateway, frame: B.Frame) -> None:
        for c in B.chunk(frame.encode(), self.stream):
            gw.on_ble_write(c)

    def kind(self, k: int) -> list[B.Frame]:
        return [f for f in self.frames if f.kind == k]

    def statuses(self, app_id: int) -> list[int]:
        return [f.payload[0] for f in self.kind(B.KIND_STATUS) if f.msg_id == app_id]


def _line3(test: unittest.TestCase, **gw_kw):
    """3 台直線（1–2–3）。gw_kw は全 Pi のゲートウェイに渡す。"""
    p = RadioParams(shadowing_sigma_db=0.0, fading_sigma_db=0.0, packet_error_rate=0.0)
    pos = line(3, p.nominal_range_m(margin_db=8.0))
    gws: dict[int, MeshGateway] = {}
    phones: dict[int, _Phone] = {}

    def factory(ctx):
        return ReliableRouter(ctx, hop_limit=3, group_key=GROUP_KEY, startup_announce_spread=100.0,
                              on_event=lambda e, i, a=ctx.address: gws[a].on_event(e, i))
    sim = Simulator(pos, factory, p, seed=7)
    for a, node in sim.nodes.items():
        phone = _Phone(a)
        store = Store()
        test.addCleanup(store.close)
        gw = MeshGateway(node, node.router, store, phone.on_notify, info={"name": "n{}".format(a)},
                         wall=lambda: sim.now, **gw_kw)
        node.deliver = gw.on_deliver
        gws[a], phones[a] = gw, phone
        gw.start()
    sim.run(200.0)
    for a in sim.nodes:
        phones[a].write(gws[a], B.Frame(B.KIND_HELLO, payload=hello_payload(bytes([a]) * 8, 0)))
    return sim, gws, phones


# ════════════════════════════════════════════════════════════
#  メーター
# ════════════════════════════════════════════════════════════
class AirtimeLogTest(unittest.TestCase):
    def test_used_is_unchanged_and_breakdown_adds_up(self):
        log = AirtimeLog(3600.0)
        log.add(0.0, 1.0, "own")
        log.add(10.0, 0.5, "relay")
        log.add(20.0, 0.25, "ack")
        log.add(30.0, 0.125)                 # 種類なし（古い呼び方）は own に数える
        self.assertEqual(log.used(30.0), 1.875)
        bd = log.breakdown(30.0)
        self.assertEqual(set(bd), set(USES))
        self.assertEqual(bd["own"], 1.125)
        self.assertEqual(bd["relay"], 0.5)
        self.assertAlmostEqual(sum(bd.values()), log.used(30.0))

    def test_recovering_and_since_and_bins(self):
        log = AirtimeLog(3600.0)
        log.add(0.0, 2.0, "own")             # 3600 秒で窓から抜ける
        log.add(3000.0, 1.0, "own")          # 6600 秒で抜ける
        now = 3100.0
        self.assertEqual(log.recovering(now, 600.0), 2.0, "10 分後には 0 秒の送信が抜ける")
        self.assertEqual(log.recovering(now, 60.0), 0.0)
        self.assertEqual(log.since(now, 300.0), 1.0)
        bins = log.per_bin(now, 60.0)
        self.assertEqual(len(bins), 60)
        self.assertAlmostEqual(sum(bins), 3.0)
        self.assertEqual(bins[-2], 1.0, "100 秒前の送信は最後から 2 番目の区間")
        log.used(3700.0)                     # 窓から抜けたものは消える
        self.assertEqual(log.breakdown(3700.0)["own"], 1.0)


class AirtimeReportTest(unittest.TestCase):
    def test_report_matches_budget_and_breakdown(self):
        sim, gws, phones = _line3(self)
        phones[1].write(gws[1], B.Frame(B.KIND_MSG, 5, dest=3, payload="けが人 2 名".encode()))
        sim.run(sim.now + 60)
        r2 = sim.nodes[2].router
        rep = r2.airtime_report()
        self.assertAlmostEqual(rep["used"], round(r2.budget_used(), 2))
        self.assertAlmostEqual(sum(rep["breakdown"].values()), rep["used"], places=1)
        self.assertGreater(rep["breakdown"]["relay"], 0, "2 は 1→3 を転送した")
        self.assertGreater(rep["breakdown"]["announce"], 0)
        self.assertGreater(rep["rx_1m"], 0, "直近 1 分に受信した")
        self.assertEqual(len(rep["per_min"]), 60)
        self.assertTrue(rep["provisional"])
        self.assertGreater(rep["left_msgs"], 1000)
        rep1 = sim.nodes[1].router.airtime_report()
        self.assertGreater(rep1["breakdown"]["own"], 0)
        self.assertGreater(sim.nodes[3].router.airtime_report()["breakdown"]["ack"], 0)

    def test_airtime_over_ble(self):
        sim, gws, phones = _line3(self)
        info = json.loads(phones[2].kind(B.KIND_INFO)[-1].payload)
        self.assertEqual(info["airtime"], 1)
        self.assertEqual((info["dedup"], info["recovery"]), (0, 0), "既定はどちらも off")
        phones[2].write(gws[2], B.Frame(B.KIND_AIRTIME_REQ))
        got = phones[2].kind(B.KIND_AIRTIME)
        self.assertEqual(len(got), 1)
        rep = json.loads(got[0].payload)
        self.assertEqual(rep["budget"], 360.0)
        self.assertIn("breakdown", rep)
        self.assertLessEqual(len(got[0].encode()), B.CHUNK_DATA * B.MAX_CHUNKS)

    def test_gateway_without_meter(self):
        """メーターを持たないルーター（テスト用の代わりなど）でも動く。"""
        class _R:
            nodedb = type("D", (), {"nodes": {}, "presence": {}})()
        phone = _Phone(1)
        store = Store()
        self.addCleanup(store.close)
        node = type("C", (), {"address": 1, "now": lambda self: 0.0,
                              "call_later": lambda self, d, f: None})()
        gw = MeshGateway(node, _R(), store, phone.on_notify)
        self.assertNotIn("airtime", gw.info)
        phone.write(gw, B.Frame(B.KIND_AIRTIME_REQ))
        self.assertEqual(phone.kind(B.KIND_AIRTIME), [])


# ════════════════════════════════════════════════════════════
#  生存の確認（③）
# ════════════════════════════════════════════════════════════
class PresenceTest(unittest.TestCase):
    def test_nodes_have_presence_and_neighbors_untouched(self):
        sim, gws, phones = _line3(self)
        db1 = sim.nodes[1].router.nodedb
        self.assertIn(2, db1.presence)
        self.assertIsNotNone(db1.presence[2].last_direct, "2 は 1 の隣")
        self.assertIn(3, db1.presence)
        self.assertIsNone(db1.presence[3].last_direct, "3 の電波は 1 に直接は届かない")
        self.assertNotIn(3, db1.neighbors)
        phones[1].write(gws[1], B.Frame(B.KIND_NODES_REQ))
        nodes = {n["addr"]: n for n in json.loads(phones[1].kind(B.KIND_NODES)[-1].payload)}
        self.assertEqual(set(nodes), {2, 3})
        n2, n3 = nodes[2], nodes[3]
        self.assertTrue(n2["known"])
        self.assertIsNotNone(n2["direct_sec"])
        self.assertEqual(n2["t_ok"], 1200)
        self.assertIsNone(n3["direct_sec"])
        self.assertEqual(n3["t_ok"], 2250, "遠いノードは ANNOUNCE の間隔の 2.5 倍")
        self.assertLessEqual(n2["seen_sec"], n2["heard_sec"])
        self.assertIn("heard_sec", n3, "古いアプリが使う項目は残す")

    def test_any_packet_refreshes_presence(self):
        sim, gws, phones = _line3(self)
        db1 = sim.nodes[1].router.nodedb
        before = db1.presence[2].last_direct
        sim.run(sim.now + 100)
        self.assertEqual(db1.presence[2].last_direct, before, "何も送らなければ変わらない")
        # 3 がブロードキャストを出す → 2 が中継 → 1 は 2 の電波を直接、3 を間接に聞く
        phones[3].write(gws[3], B.Frame(B.KIND_MSG, 1, dest=B.BROADCAST, payload=b"hi"))
        sim.run(sim.now + 30)
        self.assertGreater(db1.presence[2].last_direct, before)
        self.assertGreater(db1.presence[3].last_seen, before)

    def test_unknown_node_listed_by_presence(self):
        sim, gws, phones = _line3(self)
        db1 = sim.nodes[1].router.nodedb
        db1.saw(0x55, sim.now, direct=True)         # 鍵はまだ知らないが、電波は聞こえた
        phones[1].write(gws[1], B.Frame(B.KIND_NODES_REQ))
        nodes = {n["addr"]: n for n in json.loads(phones[1].kind(B.KIND_NODES)[-1].payload)}
        self.assertFalse(nodes[0x55]["known"])
        self.assertEqual(nodes[0x55]["seen_sec"], 0)
        self.assertEqual(nodes[0x55]["hops"], 1)


# ════════════════════════════════════════════════════════════
#  R2: 重複の排除
# ════════════════════════════════════════════════════════════
class DedupTest(unittest.TestCase):
    def test_wrap_roundtrip_and_plain_text(self):
        body = "物資".encode()
        self.assertEqual(unwrap_app_mid(wrap_app_mid(0xDEADBEEF, body)), (0xDEADBEEF, body))
        self.assertEqual(unwrap_app_mid(body), (None, body))
        self.assertEqual(unwrap_app_mid(b""), (None, b""))
        self.assertEqual(unwrap_app_mid(b"\xae\x01"), (None, b"\xae\x01"), "短すぎるものはそのまま")

    def test_store_dedups_by_app_mid(self):
        s = Store()
        self.addCleanup(s.close)
        self.assertEqual(s.add_inbox(1, 2, 100, b"a", 0, app_mid=7), 1)
        self.assertIsNone(s.add_inbox(1, 2, 101, b"a", 1, app_mid=7), "送り直し（msg_id が違う）")
        self.assertEqual(s.add_inbox(3, 2, 102, b"a", 2, app_mid=7), 2, "送信元が違えば別")
        self.assertEqual(s.add_inbox(1, 2, 103, b"b", 3), 3, "ID なしはこれまでどおり")

    def test_old_store_db_is_migrated(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "store.db")
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE inbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, src INTEGER NOT NULL,
                dest INTEGER NOT NULL, mesh_msg_id INTEGER NOT NULL, payload BLOB NOT NULL,
                received_at REAL NOT NULL, UNIQUE (src, mesh_msg_id));
            CREATE TABLE outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, client_id BLOB,
                app_msg_id INTEGER NOT NULL, dest INTEGER NOT NULL, payload BLOB NOT NULL,
                created_at REAL NOT NULL, state INTEGER NOT NULL, mesh_msg_id INTEGER,
                retries INTEGER NOT NULL DEFAULT 0, next_try_at REAL, hops INTEGER,
                updated_at REAL NOT NULL);
            INSERT INTO inbox (src, dest, mesh_msg_id, payload, received_at) VALUES (1, 2, 5, x'61', 0);
            INSERT INTO outbox (app_msg_id, dest, payload, created_at, state, updated_at)
                VALUES (9, 3, x'62', 0, 5, 0);
        """)
        db.commit()
        db.close()
        s = Store(path)
        self.addCleanup(s.close)
        self.assertEqual(s.last_seq(), 1, "古い受信箱は残る")
        self.assertIsNone(s.outbox_get(1).app_mid)
        self.assertEqual(s.add_inbox(1, 2, 6, b"c", 1, app_mid=3), 2)
        rid = s.add_outbox(None, 10, 3, b"d", 1, app_mid=44)
        self.assertEqual(s.outbox_get(rid).app_mid, 44)

    def test_resend_is_not_shown_twice(self):
        """ACK が失われて送信箱が送り直しても、宛先のスマホには 1 回だけ届く。"""
        sim, gws, phones = _line3(self, msg_dedup=True, retry_base=60.0)
        info = json.loads(phones[1].kind(B.KIND_INFO)[-1].payload)
        self.assertEqual(info["dedup"], 1)
        gw1 = gws[1]
        phones[1].write(gw1, B.Frame(B.KIND_MSG, 11, dest=3, payload="水が足りない".encode()))
        sim.run(sim.now + 60)
        self.assertEqual(phones[1].statuses(11)[-1], B.ST_DELIVERED)
        item = gw1.store.outbox_get(1)
        self.assertIsNotNone(item.app_mid)
        # ACK が失われた扱いで、同じ行をもう一度送る（新しいメッシュの msg_id で出る）
        gw1._send_row(item)
        sim.run(sim.now + 60)
        self.assertNotEqual(gw1.store.outbox_get(1).mesh_msg_id, item.mesh_msg_id)
        got = [f for f in phones[3].kind(B.KIND_MSG) if f.src == 1]
        self.assertEqual([f.payload.decode() for f in got], ["水が足りない"], "ID は外してスマホへ")

    def test_without_dedup_old_behaviour(self):
        sim, gws, phones = _line3(self)
        gw1 = gws[1]
        phones[1].write(gw1, B.Frame(B.KIND_MSG, 11, dest=3, payload=b"x"))
        sim.run(sim.now + 60)
        self.assertIsNone(gw1.store.outbox_get(1).app_mid)
        gw1._send_row(gw1.store.outbox_get(1))
        sim.run(sim.now + 60)
        self.assertEqual(len([f for f in phones[3].kind(B.KIND_MSG) if f.src == 1]), 2,
                         "off ではこれまでどおり 2 回届く（R2 の前の動き）")

    def test_broadcast_with_dedup_reaches_all(self):
        sim, gws, phones = _line3(self, msg_dedup=True)
        phones[2].write(gws[2], B.Frame(B.KIND_MSG, 3, dest=B.BROADCAST, payload=b"all"))
        sim.run(sim.now + 60)
        for a in (1, 2, 3):
            self.assertEqual([f.payload for f in phones[a].kind(B.KIND_MSG)], [b"all"])

    def test_on_deliver_unwraps(self):
        sim, gws, phones = _line3(self)
        gws[1].on_deliver(Delivery(3, 1, 500, wrap_app_mid(9, b"m")))
        gws[1].on_deliver(Delivery(3, 1, 501, wrap_app_mid(9, b"m")))
        self.assertEqual([f.payload for f in phones[1].kind(B.KIND_MSG)], [b"m"])


# ════════════════════════════════════════════════════════════
#  R1: 電波の回復を合図に送り直す
# ════════════════════════════════════════════════════════════
class RecoveryResendTest(unittest.TestCase):
    def _outage(self, **gw_kw):
        sim, gws, phones = _line3(self, retry_base=900.0, **gw_kw)
        sim.nodes[3].alive = False
        phones[1].write(gws[1], B.Frame(B.KIND_MSG, 21, dest=3, payload=b"later"))
        sim.run(sim.now + 300)
        self.assertEqual(phones[1].statuses(21)[-1], B.ST_WAITING)
        sim.nodes[3].alive = True
        back = sim.now
        sim.nodes[3].router.announce()       # 戻った 3 の電波（ANNOUNCE）を 2 経由で 1 が聞く
        return sim, gws, phones, back

    def test_resend_soon_after_dest_is_heard(self):
        sim, gws, phones, back = self._outage(resend_on_recovery=True)
        sim.run(back + 120)
        self.assertEqual(phones[1].statuses(21)[-1], B.ST_DELIVERED,
                         "次の送り直し（約 15 分後）を待たずに届く")
        self.assertIn(b"later", [f.payload for f in phones[3].kind(B.KIND_MSG)])

    def test_off_waits_for_timer(self):
        sim, gws, phones, back = self._outage()
        sim.run(back + 120)
        self.assertEqual(phones[1].statuses(21)[-1], B.ST_WAITING, "off ではこれまでどおり時刻まで待つ")

    def test_recovery_is_capped(self):
        sim, gws, phones = _line3(self, retry_base=900.0, resend_on_recovery=True, recovery_max=2)
        gw1 = gws[1]
        sim.nodes[3].alive = False
        phones[1].write(gw1, B.Frame(B.KIND_MSG, 22, dest=3, payload=b"x"))
        sim.run(sim.now + 300)
        sends = []
        orig = gw1._send_row
        gw1._send_row = lambda item: (sends.append(item.id), orig(item))
        db1 = sim.nodes[1].router.nodedb
        for _ in range(5):                     # 片方向のリンク: 3 は聞こえるが 1 の送信は届かない
            db1.saw(3, sim.now, direct=False)
            sim.run(sim.now + 250)
        self.assertEqual(gw1._recovered, {1: 2}, "前倒しは 1 通あたり recovery_max 回まで")
        self.assertLessEqual(len(sends), 3, "前倒し 2 回 + 時刻どおりの送り直し")


class ConfigFlagTest(unittest.TestCase):
    def _load(self, extra: str):
        cp = configparser.ConfigParser()
        cp.read_string("[E220-900JP]\nown_address = 3\n" + extra)
        return load_mesh_config(cp, "/tmp/setting.ini")

    def test_defaults_off(self):
        mc = self._load("")
        self.assertFalse(mc.msg_dedup)
        self.assertFalse(mc.resend_on_recovery)

    def test_on_with_inline_comment(self):
        mc = self._load("msg_dedup = on   # 全台を更新してから\nresend_on_recovery = true\n")
        self.assertTrue(mc.msg_dedup)
        self.assertTrue(mc.resend_on_recovery)

    def test_bad_value(self):
        with self.assertRaises(ValueError):
            self._load("msg_dedup = maybe\n")


if __name__ == "__main__":
    unittest.main()
