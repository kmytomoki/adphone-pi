# -*- coding: utf-8 -*-
"""E220 の SF・帯域幅の読み書き（mesh/e220config.py）のテスト。偽のシリアルと GPIO で動かす。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p "test_e220config.py" -v
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh.e220config import AIR_BITS, E220Config, is_valid  # noqa: E402

BAUD_9600 = 0b011_00000


class _Gpio:
    def __init__(self):
        self.config_mode = False
        self.history: list[bool] = []

    def set_config_mode(self, on: bool) -> None:
        self.config_mode = on
        self.history.append(on)


class _Serial:
    """設定モードのときだけレジスタの読み書きに答える E220 の代わり。"""

    def __init__(self, gpio: _Gpio, reg0: int, write_ok: bool = True):
        self.gpio = gpio
        self.reg0 = reg0
        self.write_ok = write_ok
        self.written: list[bytes] = []
        self._rx = bytearray()
        self.resets = 0

    def reset_input_buffer(self) -> None:
        self._rx.clear()
        self.resets += 1

    def write(self, data: bytes) -> None:
        self.written.append(bytes(data))
        if not self.gpio.config_mode:
            return
        if data[:3] == b"\xC1\x02\x01":
            self._rx.extend(b"\xC1\x02\x01" + bytes([self.reg0]))
        elif data[:3] == b"\xC0\x02\x01":
            if self.write_ok:
                self.reg0 = data[3]
            self._rx.extend(b"\xC1\x02\x01" + bytes([self.reg0]))

    def flush(self) -> None:
        pass

    @property
    def in_waiting(self) -> int:
        return len(self._rx)

    def read(self, n: int) -> bytes:
        out = bytes(self._rx[:n])
        del self._rx[:n]
        return out


class E220ConfigTest(unittest.TestCase):
    def _make(self, reg0: int = BAUD_9600 | AIR_BITS[(125, 7)], **serial_kw):
        self.t = 0.0
        self.gpio = _Gpio()
        self.ser = _Serial(self.gpio, reg0, **serial_kw)
        self.flushed = 0

        def flush():
            self.flushed += 1

        def sleep(sec):
            self.t += sec
        return E220Config(lambda: self.ser, self.gpio, flush, sleep=sleep, clock=lambda: self.t)

    def test_read_air(self):
        cfg = self._make(BAUD_9600 | AIR_BITS[(250, 9)])
        self.assertEqual(cfg.read_air(), (9, 250))
        self.assertEqual(self.gpio.history, [True, False], "読んだら通常モードに戻す")
        self.assertEqual(self.flushed, 1)

    def test_write_keeps_baud_bits(self):
        cfg = self._make()
        self.assertTrue(cfg.write_air(9, 125))
        self.assertEqual(self.ser.reg0, BAUD_9600 | AIR_BITS[(125, 9)])
        self.assertEqual(self.ser.written[-1], bytes([0xC0, 0x02, 0x01, self.ser.reg0]))
        self.assertFalse(self.gpio.config_mode)

    def test_write_fails_when_value_does_not_stick(self):
        cfg = self._make(write_ok=False)
        self.assertFalse(cfg.write_air(9, 125))
        self.assertFalse(self.gpio.config_mode)

    def test_no_reply_when_m0_m1_do_not_move(self):
        cfg = self._make()
        self.gpio.set_config_mode = lambda on: None     # GND 直結の配線: 設定モードに入れない
        self.assertIsNone(cfg.read_air())
        self.assertFalse(cfg.write_air(9, 125))

    def test_gpio_error_returns_to_failure(self):
        cfg = self._make()

        def broken(on):
            raise OSError("pinctrl failed")
        self.gpio.set_config_mode = broken
        self.assertIsNone(cfg.read_air())

    def test_no_gpio(self):
        cfg = E220Config(lambda: None, None)
        self.assertIsNone(cfg.read_air())
        self.assertFalse(cfg.write_air(7, 125))

    def test_invalid_combination_is_not_written(self):
        cfg = self._make()
        self.assertFalse(is_valid(11, 125))
        self.assertFalse(cfg.write_air(11, 125))
        self.assertEqual(self.ser.written, [])

    def test_table_matches_the_datasheet_ranges(self):
        self.assertEqual(sorted(sf for bw, sf in AIR_BITS if bw == 125), [5, 6, 7, 8, 9])
        self.assertEqual(sorted(sf for bw, sf in AIR_BITS if bw == 250), [5, 6, 7, 8, 9, 10])
        self.assertEqual(sorted(sf for bw, sf in AIR_BITS if bw == 500), [5, 6, 7, 8, 9, 10, 11])


if __name__ == "__main__":
    unittest.main()
