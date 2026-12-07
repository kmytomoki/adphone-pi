# -*- coding: utf-8 -*-
"""ノードの GNSS（mesh/gnss.py）と、ゲートウェイがスマホへ送る GNSS のテスト。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p test_gnss.py -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import bleproto as B  # noqa: E402
from mesh import gnss as G  # noqa: E402
from mesh.gateway import MeshGateway, hello_payload  # noqa: E402
from mesh.store import Store  # noqa: E402
from test_rangetest import _Clock  # noqa: E402


def nmea(body: str) -> str:
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return "${}*{:02X}\r\n".format(body, cs)


# 那覇あたり: 26°12.7500'N = 26.2125, 127°40.7520'E = 127.6792
def gga(quality=1, sats=8, hdop="0.9", lat="2612.7500", ns="N", lon="12740.7520", ew="E") -> str:
    return nmea("GNGGA,012345.000,{},{},{},{},{},{:02d},{},12.3,M,30.0,M,,".format(
        lat, ns, lon, ew, quality, sats, hdop))


def rmc(valid=True) -> str:
    return nmea("GNRMC,012345.000,{},2612.7500,N,12740.7520,E,0.00,0.00,191126,,,A".format("A" if valid else "V"))


class _Clk:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class NmeaTest(unittest.TestCase):
    def test_parse_gga(self):
        m = G.parse_nmea(gga())
        self.assertEqual(m["type"], "GGA")
        self.assertAlmostEqual(m["lat"], 26.2125, places=6)
        self.assertAlmostEqual(m["lon"], 127.6792, places=6)
        self.assertEqual((m["quality"], m["sats"], m["hdop"], m["alt"]), (1, 8, 0.9, 12.3))

    def test_south_west_and_other_talker(self):
        m = G.parse_nmea(nmea("GPGGA,0,3330.0000,S,07030.0000,W,1,05,1.0,0,M,0,M,,"))
        self.assertAlmostEqual(m["lat"], -33.5)
        self.assertAlmostEqual(m["lon"], -70.5)

    def test_bad_checksum_and_other_sentences_are_ignored(self):
        line = gga().strip()
        bad = line[:-2] + ("00" if line[-2:] != "00" else "01")
        self.assertIsNone(G.parse_nmea(bad))
        self.assertIsNone(G.parse_nmea(nmea("GNGSV,1,1,00")))
        self.assertIsNone(G.parse_nmea("garbage"))

    def test_no_fix_gga(self):
        m = G.parse_nmea(nmea("GNGGA,012345.000,,,,,0,00,25.5,,M,,M,,"))
        self.assertEqual(m["quality"], 0)
        self.assertIsNone(m["lat"])


class GnssStateTest(unittest.TestCase):
    def setUp(self):
        self.mono, self.wall = _Clk(), _Clk()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "gnss_install.json")

    def _state(self) -> G.GnssState:
        return G.GnssState(self.path, mono=self.mono, wall=self.wall)

    def test_live_fix_then_stale(self):
        s = self._state()
        self.assertEqual(s.snapshot().kind, G.KIND_NONE)
        s.feed_line(rmc())
        s.feed_line(gga(hdop="1.2"))
        snap = s.snapshot()
        self.assertEqual(snap.kind, G.KIND_LIVE)
        self.assertEqual(snap.fix.acc_m, 6.0, "HDOP 1.2 × 5m")
        self.mono.t += G.FRESH_SEC + 1
        self.assertEqual(s.snapshot().kind, G.KIND_NONE, "古い測位は使わない（設置位置もまだない）")

    def test_lost_fix_clears_live(self):
        s = self._state()
        s.feed_line(gga())
        s.feed_line(gga(quality=0))
        self.assertEqual(s.snapshot().kind, G.KIND_NONE)
        s.feed_line(gga())
        s.feed_line(rmc(valid=False))
        self.assertEqual(s.snapshot().kind, G.KIND_NONE)

    def _collect(self, s: G.GnssState, n: int, hdop="0.9"):
        for _ in range(n):
            self.mono.t += 1
            s.feed_line(gga(hdop=hdop))

    def test_install_position_is_saved_and_survives_restart(self):
        s = self._state()
        self._collect(s, G.INSTALL_MIN_SAMPLES - 1)
        self.assertIsNone(s.install, "まだ数が足りない")
        self._collect(s, 1)
        self.assertIsNotNone(s.install)
        self.assertTrue(os.path.exists(self.path))
        # 屋内に移って測位できなくなっても、保存した設置位置を返す
        self.mono.t += G.FRESH_SEC + 1
        self.wall.t += 120
        snap = s.snapshot()
        self.assertEqual(snap.kind, G.KIND_SAVED)
        self.assertAlmostEqual(snap.fix.lat, 26.2125, places=6)
        self.assertEqual(snap.age_sec, 120)
        # 再起動しても残る
        again = self._state()
        self.assertEqual(again.snapshot().kind, G.KIND_SAVED)

    def test_poor_fixes_are_not_used_for_install(self):
        s = self._state()
        self._collect(s, G.INSTALL_MIN_SAMPLES + 5, hdop="9.0")     # 45m
        self.assertIsNone(s.install)
        self.assertEqual(s.snapshot().kind, G.KIND_LIVE, "今の位置としては返す")

    def test_broken_install_file_is_ignored(self):
        with open(self.path, "w") as f:
            f.write("{broken")
        self.assertEqual(self._state().snapshot().kind, G.KIND_NONE)


class ReaderTest(unittest.TestCase):
    def test_reader_feeds_lines_from_port(self):
        lines = [rmc().encode(), gga().encode()]

        class _Port:
            def readline(self_inner):
                if lines:
                    return lines.pop(0)
                reader.stop()
                return b""

            def close(self_inner):
                pass

        state = G.GnssState(None)
        reader = G.GnssReader("/dev/fake", 9600, state, open_serial=lambda p, b: _Port())
        reader._run()
        self.assertEqual(reader.snapshot().kind, G.KIND_LIVE)

    def test_settings(self):
        import configparser
        cfg = configparser.ConfigParser()
        self.assertIsNone(G.load_gnss_settings(cfg))
        cfg.read_string("[GNSS]\nport=\nbaud=9600\n")
        self.assertIsNone(G.load_gnss_settings(cfg), "port が空なら使わない")
        cfg.read_string("[GNSS]\nport=/dev/ttyAMA5\nbaud=115200\n")
        self.assertEqual(G.load_gnss_settings(cfg), ("/dev/ttyAMA5", 115200))


class GatewayGnssTest(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock(1)
        self.store = Store()
        self.addCleanup(self.store.close)
        self.frames: list[B.Frame] = []
        self._r = B.Reassembler()
        self.state = G.GnssState(None, mono=self.clock.now)
        self.gw = MeshGateway(self.clock, None, self.store, self._on_notify, gnss=self.state,
                              wall=lambda: 1000.0)
        self.gw.start()

    def _on_notify(self, chunk: bytes) -> None:
        got = self._r.add(chunk, 0)
        if got:
            self.frames.append(B.Frame.decode(got[1]))

    def _write(self, frame: B.Frame) -> None:
        for c in B.chunk(frame.encode(), 3):
            self.gw.on_ble_write(c)

    def _gnss(self) -> list[dict]:
        return [B.parse_gnss(f.payload) for f in self.frames if f.kind == B.KIND_GNSS]

    def test_info_and_hello_send_position(self):
        self.state.feed_line(gga())
        self._write(B.Frame(B.KIND_HELLO, payload=hello_payload(b"x" * 8, 0)))
        import json
        info = json.loads([f for f in self.frames if f.kind == B.KIND_INFO][0].payload)
        self.assertEqual(info["gnss"], 1)
        got = self._gnss()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["kind"], got[0]["acc_m"], got[0]["sats"]), (G.KIND_LIVE, 4, 8))
        self.assertAlmostEqual(got[0]["lat"], 26.2125, places=6)

    def test_request_and_push_on_change(self):
        self._write(B.Frame(B.KIND_GNSS_REQ))
        self.assertEqual([g["kind"] for g in self._gnss()], [G.KIND_NONE])
        self.clock.advance(5)
        self.assertEqual(len(self._gnss()), 1, "変わっていなければ送らない")
        self.state.feed_line(gga())
        self.clock.advance(5)
        self.assertEqual([g["kind"] for g in self._gnss()], [G.KIND_NONE, G.KIND_LIVE], "測位したら送る")
        n = len(self._gnss())
        self.clock.advance(31)
        self.assertGreater(len(self._gnss()), n, "変わらなくても 30 秒ごとに送り直す")

    def test_payload_is_15_bytes(self):
        """アプリ（lib/bleProtocol.ts の parseGnss）は 15 バイト未満を捨てる。長さを変えるときは両方そろえる"""
        self.assertEqual(len(B.gnss_payload(1, 26.5, 128.0, 18, 7, 3)), 15)
        self.assertEqual(len(B.gnss_payload(0, None, None, None, None, None)), 15)

    def test_payload_roundtrip_without_position(self):
        p = B.parse_gnss(B.gnss_payload(0, None, None, None, None, None))
        self.assertEqual(p, {"kind": 0, "lat": None, "lon": None, "acc_m": None, "sats": None, "age_sec": None})


if __name__ == "__main__":
    unittest.main()
