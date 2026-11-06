# -*- coding: utf-8 -*-
"""
mesh/e220config.py  ―  E220-900JP の SF・帯域幅をブリッジの動作中に読み書きする（距離テスト用）

M0/M1 を High にして設定モードに入り、レジスタ 02H（REG0）を読み書きして、通常モードに戻す。
REG0 の上位 3 ビットはボーレート、下位 5 ビットが空中速度（SF と帯域幅の組み合わせ）。
1 回に約 3 秒かかり、その間は電波を送受信できない。
    読み  C1 02 01        → C1 02 01 <REG0>
    書き  C0 02 01 <REG0> → C1 02 01 <REG0>

レジスタへの書き込みは電源を切っても残る。setting.ini は書き換えない。
シリアルは lora_e220_b と共用するので、メッシュのスレッドからだけ呼ぶこと。
M0/M1 が GND に固定された配線では応答がないので、失敗（None / False）を返す。
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import time
from typing import Callable

log = logging.getLogger("mesh.e220config")

M0_PIN = 5
M1_PIN = 6
_AIR_MASK = 0b0001_1111

# config_code/config_cui.py の air_data_rate_bit と同じ
AIR_BITS: dict[tuple[int, int], int] = {
    (125, 5): 0b00000, (125, 6): 0b00100, (125, 7): 0b01000, (125, 8): 0b01100, (125, 9): 0b10000,
    (250, 5): 0b00001, (250, 6): 0b00101, (250, 7): 0b01001, (250, 8): 0b01101, (250, 9): 0b10001,
    (250, 10): 0b10101,
    (500, 5): 0b00010, (500, 6): 0b00110, (500, 7): 0b01010, (500, 8): 0b01110, (500, 9): 0b10010,
    (500, 10): 0b10110, (500, 11): 0b11010,
}
_AIR_NAMES = {bits: key for key, bits in AIR_BITS.items()}


def is_valid(sf: int, bw_khz: int) -> bool:
    return (bw_khz, sf) in AIR_BITS


class PinctrlGpio:
    """Raspberry Pi OS 標準の pinctrl コマンドで M0/M1 を動かす（Python の追加ライブラリがいらない）。"""

    def set_config_mode(self, on: bool) -> None:
        level = "dh" if on else "dl"
        for pin in (M0_PIN, M1_PIN):
            subprocess.run(["pinctrl", "set", str(pin), "op", level], check=True, timeout=5)


class RpiGpio:
    """pinctrl がないとき用。"""

    def __init__(self):
        import RPi.GPIO as GPIO
        self._gpio = GPIO
        GPIO.setmode(GPIO.BCM)
        GPIO.setwarnings(False)
        GPIO.setup(M0_PIN, GPIO.OUT)
        GPIO.setup(M1_PIN, GPIO.OUT)

    def set_config_mode(self, on: bool) -> None:
        level = self._gpio.HIGH if on else self._gpio.LOW
        self._gpio.output(M0_PIN, level)
        self._gpio.output(M1_PIN, level)


def make_gpio():
    """使える GPIO の手段を返す。なければ None（読み書きは失敗になる）。"""
    if shutil.which("pinctrl"):
        return PinctrlGpio()
    try:
        return RpiGpio()
    except (ImportError, RuntimeError) as e:
        log.warning("[E220] M0/M1 を動かす手段がありません: %s", e)
        return None


class E220Config:
    def __init__(self, serial_getter: Callable[[], object], gpio, flush_rx: Callable[[], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 settle: float = 1.0, reply_wait: float = 1.0):
        self._serial = serial_getter
        self._gpio = gpio
        self._flush_rx = flush_rx
        self._sleep = sleep
        self._clock = clock
        self._settle = settle
        self._reply_wait = reply_wait

    def read_air(self) -> tuple[int, int] | None:
        """今の (SF, 帯域幅 kHz) を読む。読めなければ None。"""
        reg0 = self._session(lambda ser: self._read_reg0(ser))
        if reg0 is None:
            return None
        got = _AIR_NAMES.get(reg0 & _AIR_MASK)
        return None if got is None else (got[1], got[0])

    def write_air(self, sf: int, bw_khz: int) -> bool:
        """SF と帯域幅を書き込み、応答で確かめる。ボーレートのビットは変えない。"""
        bits = AIR_BITS.get((bw_khz, sf))
        if bits is None:
            return False

        def work(ser):
            reg0 = self._read_reg0(ser)
            if reg0 is None:
                return False
            value = (reg0 & ~_AIR_MASK & 0xFF) | bits
            return self._command(ser, bytes([0xC0, 0x02, 0x01, value])) == value
        return bool(self._session(work))

    def _session(self, work):
        """設定モードに入って work(ser) を実行し、必ず通常モードに戻す。"""
        if self._gpio is None:
            return None
        try:
            self._gpio.set_config_mode(True)
            self._sleep(self._settle)
            return work(self._serial())
        except Exception as e:      # シリアル・GPIO の異常で、メッシュのループを止めない
            log.warning("[E220] 設定の読み書きに失敗しました: %s", e)
            return None
        finally:
            self._back_to_normal()

    def _back_to_normal(self) -> None:
        try:
            self._gpio.set_config_mode(False)
            self._sleep(self._settle)
            self._serial().reset_input_buffer()
        except Exception as e:
            log.warning("[E220] 通常モードに戻すのに失敗しました: %s", e)
        if self._flush_rx is not None:
            self._flush_rx()

    def _read_reg0(self, ser) -> int | None:
        return self._command(ser, bytes([0xC1, 0x02, 0x01]))

    def _command(self, ser, command: bytes) -> int | None:
        """コマンドを送り、応答 C1 02 01 <値> の値を返す。応答がなければ None。"""
        ser.reset_input_buffer()
        ser.write(command)
        ser.flush()
        reply = bytearray()
        deadline = self._clock() + self._reply_wait
        while len(reply) < 4 and self._clock() < deadline:
            n = ser.in_waiting
            if n:
                reply.extend(ser.read(n))
            else:
                self._sleep(0.02)
        if len(reply) >= 4 and bytes(reply[:3]) == b"\xC1\x02\x01":
            return reply[3]
        log.warning("[E220] 設定モードの応答がありません（M0/M1 の配線を確認）: %s", reply.hex())
        return None
