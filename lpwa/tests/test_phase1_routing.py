# -*- coding: utf-8 -*-
"""ルーティング改善 Phase 1 のテスト（ROUTING_PLAN.md 参照）。

実機なしで動く: setting.ini は一時ファイル、シリアルは偽物、bless はスタブに差し替える。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest

_LPWA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BRIDGE_DIR = os.path.join(_LPWA_DIR, "..", "ble_final_version")
sys.path.insert(0, _LPWA_DIR)

_INI = """[E220-900JP]
own_address=2  # コメントつきでも読めること
target_address=3
ttl=3
rssi_byte_flag=1
packet_gap_sec=0.05
transport_frame_enabled=1
transport_legacy_fallback=0
relay_jitter_ms=0
"""
_tmp = tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False, encoding="utf-8")
_tmp.write(_INI)
_tmp.close()
os.environ["ADREN_LPWA_CONFIG"] = _tmp.name

import lora_e220_b as radio  # noqa: E402


class FakeSerial:
    """in_waiting / read だけを持つ偽シリアル。chunks を 1 回の読み取りごとに 1 つ返す。"""

    def __init__(self, chunks: list[bytes]):
        self.chunks = list(chunks)
        self.is_open = True
        self.written = bytearray()
        self.out_waiting = 0

    @property
    def in_waiting(self) -> int:
        return len(self.chunks[0]) if self.chunks else 0

    def read(self, n: int) -> bytes:
        return self.chunks.pop(0)

    def write(self, data: bytes) -> None:
        self.written.extend(data)

    def flush(self) -> None:
        pass


def _air(payload: bytes, rssi: int = -80) -> bytes:
    """E220 が UART に出すバイト列（フレーム + RSSI バイト）"""
    return radio._wrap_frame(payload) + bytes([rssi & 0xFF])


def _reset_rx(chunks: list[bytes]) -> FakeSerial:
    radio._rx_buf.clear()
    radio._rx_ready.clear()
    radio._rx_last_byte_time = 0.0
    ser = FakeSerial(chunks)
    radio._serial_instance = ser
    return ser


class ConfigTest(unittest.TestCase):
    def test_reads_values_with_inline_comment(self):
        self.assertEqual(radio.SELF_ADDRESS, 2)
        self.assertEqual(radio.TARGET_ADDRESS, 3)
        self.assertEqual(radio.CONFIG_PATH, _tmp.name)

    def test_missing_config_stops_startup(self):
        env = dict(os.environ, ADREN_LPWA_CONFIG=os.path.join(_LPWA_DIR, "no_such.ini"))
        r = subprocess.run([sys.executable, "-c", "import lora_e220_b"], cwd=_LPWA_DIR,
                           env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("setting.ini", r.stderr)

    def test_missing_own_address_stops_startup(self):
        with tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False) as f:
            f.write("[E220-900JP]\ntarget_address=1\n")
        try:
            env = dict(os.environ, ADREN_LPWA_CONFIG=f.name)
            r = subprocess.run([sys.executable, "-c", "import lora_e220_b"], cwd=_LPWA_DIR,
                               env=env, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("own_address", r.stderr)
        finally:
            os.unlink(f.name)


class E220AddressingTest(unittest.TestCase):
    def test_module_header_is_always_broadcast(self):
        ser = _reset_rx([])
        radio.lora_send(b"x")
        self.assertEqual(bytes(ser.written[:3]), b"\xff\xff\x00")


class FrameStreamTest(unittest.TestCase):
    def test_two_back_to_back_packets_are_split(self):
        buf = bytearray(_air(b"first", -70) + _air(b"second", -90))
        frames = radio._extract_frames(buf, rssi_byte=True)
        self.assertEqual(frames, [(b"first", -70), (b"second", -90)])
        self.assertEqual(buf, bytearray())

    def test_partial_frame_is_kept(self):
        whole = _air(b"hello world")
        buf = bytearray(whole[:6])
        self.assertEqual(radio._extract_frames(buf, rssi_byte=True), [])
        buf.extend(whole[6:])
        self.assertEqual(radio._extract_frames(buf, rssi_byte=True), [(b"hello world", -80)])

    def test_leading_noise_is_skipped(self):
        # 一部のファームが付ける 3 バイトのルーティングヘッダなど
        buf = bytearray(b"\x00\x02\x00" + _air(b"payload"))
        self.assertEqual(radio._extract_frames(buf, rssi_byte=True), [(b"payload", -80)])

    def test_corrupted_frame_does_not_hide_next_one(self):
        bad = bytearray(_air(b"broken"))
        bad[7] ^= 0xFF
        buf = bytearray(bytes(bad) + _air(b"good"))
        self.assertEqual(radio._extract_frames(buf, rssi_byte=True), [(b"good", -80)])

    def test_false_magic_in_noise(self):
        buf = bytearray(b"AD\x07" + _air(b"ok"))   # バージョン不一致の "AD"
        self.assertEqual(radio._extract_frames(buf, rssi_byte=True), [(b"ok", -80)])


class LoraRecvTest(unittest.TestCase):
    def test_returns_packets_one_by_one(self):
        _reset_rx([_air(b"a", -60) + _air(b"b", -61)])
        self.assertEqual(radio.lora_recv(0.5), b"a")
        self.assertEqual(radio.LAST_RSSI, -60)
        self.assertEqual(radio.lora_recv(0.5), b"b")
        self.assertEqual(radio.LAST_RSSI, -61)
        self.assertIsNone(radio.lora_recv(0.1))

    def test_frame_split_across_calls(self):
        whole = _air(b"split-frame")
        ser = _reset_rx([whole[:5]])
        # 期限が来ても未完成フレームは捨てずに持ち越す
        self.assertIsNone(radio.lora_recv(0.02))
        ser.chunks.append(whole[5:])
        self.assertEqual(radio.lora_recv(0.5), b"split-frame")


# ─── ブリッジ（bless をスタブにして読み込む。test_bridge_v2 が使う） ─────────────
def _load_bridge():
    bless = types.ModuleType("bless")
    bless.BlessServer = object
    bless.GATTCharacteristicProperties = types.SimpleNamespace(
        write=1, write_without_response=2, notify=4, read=8)
    bless.GATTAttributePermissions = types.SimpleNamespace(writeable=1, readable=2)
    sys.modules.setdefault("bless", bless)
    sys.path.insert(0, os.path.normpath(_BRIDGE_DIR))
    import adphone_ble_lpwa_bridge as bridge
    return bridge


def tearDownModule():
    os.unlink(_tmp.name)


if __name__ == "__main__":
    unittest.main()
