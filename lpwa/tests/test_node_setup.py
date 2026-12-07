# -*- coding: utf-8 -*-
"""ノードの診断とセットアップ（tools/node_setup.py）のテスト。偽の Pi・偽の E220 で動かす。

    cd Raspberry/lpwa && python3 -m unittest discover -s tests -p test_node_setup.py -v
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

LPWA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, LPWA)

from mesh import packet as P  # noqa: E402
from mesh import rangetest as R  # noqa: E402
from tools import node_setup as N  # noqa: E402

KEY = "0123456789abcdef" * 4
KEY2 = "fedcba9876543210" * 4
GOOD = bytes.fromhex("0004700100c50000")          # SF9・CH0・Fixed・RSSI 有効・13dBm（pi2 と同じ設定）
BLANK = bytes.fromhex("000070000f030000")         # 2026-11-24 の pi4（未設定）
CONFIG_OK = "[all]\nenable_uart=1\ngpio=5,6=op,dl\n"
UNIT = """[Service]
ExecStartPre=-/usr/sbin/rfkill unblock bluetooth
{pin}ExecStart={py} -B {bridge}
"""
PIN = "ExecStartPre=-/usr/bin/pinctrl set 5 op dl\nExecStartPre=-/usr/bin/pinctrl set 6 op dl\n"


def recv_log(pkt: bytes, rssi: int | None = -60) -> str:
    """lora_e220_b._pop_ready と同じ形の受信ログ。"""
    return ("[LoRa Recv] RSSI: {} dBm\n".format(rssi) if rssi is not None else "") + \
        "[LoRa Recv] {} bytes: {}\n".format(len(pkt), pkt.hex()[:60])


def flood(src: int, *relays: int) -> bytes:
    p = P.Packet(P.TYPE_ANNOUNCE, src, P.BROADCAST_ADDR, 1, 3, 3, b"x" * 60)
    for a in relays:
        p = p.relayed_by(a, 20)
    return p.encode()


class FakeSerial:
    def __init__(self, pi):
        self.pi, self.rx = pi, b""

    def flush_input(self):
        self.rx = b""

    def write(self, data):
        pi = self.pi
        if pi.interrupt_on_write:
            raise KeyboardInterrupt
        if pi.gpio[5][1] != "hi" or pi.gpio[6][1] != "hi" or not pi.e220_alive:
            return                                    # 設定モードでなければ応答しない
        if data[:1] == b"\xc0":
            pi.e220_writes += 1
            if not pi.e220_readonly:
                pi.regs = data[3:9] + b"\0\0"          # 暗号キーは読み出せない
        self.rx = b"\xc1\x00\x08" + pi.regs

    def read(self, n, timeout):
        out, self.rx = self.rx[:n], self.rx[n:]
        return out

    def close(self):
        self.pi.serial_open = False


class FakePi(N.System):
    """Pi の状態を持つ偽の OS。/boot・/proc・/dev はメモリ、それ以外は一時フォルダの本物のファイル。"""

    def __init__(self, paths):
        self.paths = paths
        self.files = {"/boot/firmware/config.txt": CONFIG_OK, "/boot/firmware/cmdline.txt": "console=tty1 root=x\n",
                      "/proc/cmdline": "console=tty1 root=x\n"}
        self.dev = {"ttyS0", "ttyAMA5"}
        self.gpio = {5: ["op", "lo", "output"], 6: ["op", "lo", "output"],
                     14: ["a5", "hi", "TXD1"], 15: ["a5", "hi", "RXD1"]}
        self.regs, self.e220_alive, self.e220_readonly, self.e220_writes = GOOD, True, False, 0
        self.interrupt_on_write = self.serial_open = False
        self.stuck_low: set[int] = set()
        self.active, self.enabled, self.started = True, True, 4102444800      # 2100 年に起動 = 古くない
        self.unit: str | None = UNIT.format(pin=PIN, py=paths.venv_py, bridge=paths.bridge)
        self.bt = True
        self.venv = True
        self.log = recv_log(flood(2))
        self.other_program = ""
        self.out: list[str] = []
        self.calls: list[tuple] = []
        self.answers: list[str] = []
        self.secret = KEY
        self.restarts = 0
        self.arch = "aarch64"

    # ── ファイル ──
    @staticmethod
    def _mem(path):
        return path.startswith(("/boot", "/proc", "/dev"))

    def read(self, path):
        return self.files.get(path) if self._mem(path) else super().read(path)

    def write(self, path, text, mode, owner=None):
        if self._mem(path):
            self.files[path] = text
        else:
            super().write(path, text, mode, None)

    def exists(self, path):
        if path.startswith("/dev/"):
            return path[5:] in self.dev
        if path == self.paths.venv_py:
            return self.venv
        return path in self.files if self._mem(path) else super().exists(path)

    def listdir(self, path):
        return sorted(self.dev) if path == "/dev" else super().listdir(path)

    def open_serial(self, path):
        self.serial_open = True
        return FakeSerial(self)

    def sleep(self, sec):
        pass

    def ask(self, prompt):
        self.out.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def ask_secret(self, prompt):
        self.out.append(prompt)
        return self.secret

    def say(self, text=""):
        self.out.append(text)

    # ── コマンド ──
    def run(self, *cmd, timeout=60.0, stream=False):
        self.calls.append(cmd)
        c = list(cmd)
        if c[:3] == ["sudo", "-H", "-u"]:
            c = c[4:]
        if c[0] == "pinctrl":
            return self._pinctrl(c[1:])
        if c[0] == "systemctl":
            return self._systemctl(c[1:])
        if c[0] == "uname":
            return 0, self.arch + "\n"
        if c[0] == "hostname":
            return 0, "adren-pi4\n"
        if c[0] == "pgrep":
            return (0, self.other_program) if self.other_program else (1, "")
        if c[0] == "journalctl":
            return 0, self.log
        if c[0] == "rfkill":
            if c[1] == "unblock":
                self.bt = True
            return 0, "Soft blocked: {}\n".format("no" if self.bt else "yes")
        if c[0] == "bluetoothctl":
            return 0, "Powered: {}\n".format("yes" if self.bt else "no")
        if c[0] == "raspi-config":
            if c[2] == "do_serial_hw":
                self.files["/boot/firmware/config.txt"] += "\n[all]\nenable_uart=1\n"
            else:
                self.files["/boot/firmware/cmdline.txt"] = "console=tty1 root=x\n"
            return 0, ""
        if c[0] == "bash" and c[2:] == ["service", "install"]:
            self.unit = UNIT.format(pin=PIN, py=self.paths.venv_py, bridge=self.paths.bridge)
            self.enabled = self.active = True
            return 0, ""
        if c[:3] == ["python3", "-m", "venv"]:
            return 0, ""
        if c[0] == self.paths.venv_py or "pip" in c:
            if "pip" in c:
                self.venv = True
            return (0, "") if self.venv else (1, "")
        raise AssertionError("予期しないコマンド: {}".format(cmd))

    def _pinctrl(self, c):
        if c[0] == "set":
            pin = int(c[1])
            if c[2:] and c[2] == "op":
                self.gpio[pin] = ["op", "hi" if c[3] == "dh" and pin not in self.stuck_low else "lo", "output"]
            return 0, ""
        g = self.gpio.get(int(c[1]))
        return 0, " {}: {} -- pu | {} // GPIO{} = {}\n".format(c[1], g[0], g[1], c[1], g[2])

    def _systemctl(self, c):
        if c[0] == "is-active":
            if c[1].startswith("serial-getty"):
                return 3, "inactive\n"
            return (0, "active\n") if self.active else (3, "inactive\n")
        if c[0] == "is-enabled":
            return 0, "enabled\n" if self.enabled else "disabled\n"
        if c[0] == "cat":
            return (0, self.unit) if self.unit else (1, "")
        if c[0] == "show":
            return 0, "@{}\n".format(self.started)
        if c[0] in ("start", "stop", "restart"):
            self.active = c[0] != "stop"
            self.restarts += c[0] == "restart"
            return 0, ""
        raise AssertionError(c)

    @property
    def text(self):
        return "\n".join(self.out)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        lpwa = os.path.join(self.tmp, "adren", "lpwa")
        os.makedirs(os.path.join(lpwa, "config_code"))
        self.paths = N.Paths(lpwa)
        for f in ("fleet.ini", "setting.ini.example"):
            shutil.copy(os.path.join(LPWA, "config_code", f), os.path.join(lpwa, "config_code", f))
        t = self._get(self.paths.fleet)
        self.real_sha = N.parse_ini(t)["check"]["group_key_sha8"]
        self._put(self.paths.fleet, t.replace(self.real_sha, N.key_sha8(KEY)))
        self._put(os.path.join(lpwa, "VERSION"), "abc1234 2026-11-24\n")
        self.pi = FakePi(self.paths)
        p = mock.patch.object(N.sys, "version_info", (3, 13, 0))
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _put(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    @staticmethod
    def _get(path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def installed(self, **over):
        """セットアップ済みの pi4。"""
        fleet = N.load_fleet(self.pi, self.paths)
        base = self._get(self.paths.example)
        v = {**fleet.common, "own_address": "4", "node_name": "pi4", "group_key_hex": KEY, **over}
        self._put(self.paths.ini, N.set_ini_values(base, N.SECTION, v))
        self._put(os.path.join(self.paths.state, "identity.key"), "秘密の鍵")
        self._put(os.path.join(self.paths.state, "nodedb.json"), "{}")

    def doctor(self, **kw):
        self.pi.out.clear()
        return N.run_doctor(self.pi, self.paths, **kw)

    def setup_(self, number=None, **kw):
        kw.setdefault("yes", True)
        self.pi.out.clear()
        return N.Setup(self.pi, self.paths, N.Options(number, **kw), None, "pi", self.tmp).run()

    def snapshot(self):
        files = {}
        for d, _, names in os.walk(os.path.join(self.tmp, "adren")):
            for n in names:
                with open(os.path.join(d, n), "rb") as f:
                    files[os.path.join(d, n)] = f.read()
        return files, dict(self.pi.files), self.pi.regs, self.pi.unit, self.pi.restarts, self.pi.e220_writes

    def ini(self, section=N.SECTION):
        return N.parse_ini(self._get(self.paths.ini))[section]

    def assertSafe(self):
        self.assertEqual((self.pi.gpio[5][1], self.pi.gpio[6][1]), ("lo", "lo"), "E220 が通常モードに戻っている")
        for k in (KEY, KEY2, KEY[:12], KEY2[:12]):
            self.assertNotIn(k, self.pi.text, "鍵を表示しない")
            self.assertFalse(any(k in str(c) for c in self.pi.calls), "鍵をコマンドの引数に渡さない")


class RegsTest(unittest.TestCase):
    def _cui(self, values):
        """本物の config_cui.py --apply が書くバイト列。"""
        sent = []

        class Ser:
            in_waiting = 0

            def __init__(self, *a, **k):
                pass

            def write(self, d):
                sent.append(d)

            def flush(self):
                pass

            def close(self):
                pass
        d = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            with open(os.path.join(d, "setting.ini"), "w") as f:
                f.write("[E220-900JP]\n" + "".join("{}={}\n".format(*kv) for kv in values.items()))
            os.chdir(d)
            path = os.path.join(LPWA, "config_code", "config_cui.py")
            with open(path, encoding="utf-8") as f:
                code = compile(f.read(), path, "exec")
            with mock.patch.dict(sys.modules, serial=types.SimpleNamespace(Serial=Ser)), \
                    mock.patch.object(sys, "argv", ["config_cui.py", "/dev/x", "--apply"]), \
                    mock.patch("time.sleep"), contextlib.redirect_stdout(io.StringIO()):
                exec(code, {"__name__": "__main__"})
        finally:
            os.chdir(cwd)
            shutil.rmtree(d)
        return b"".join(sent)[3:]

    def test_same_bytes_as_config_cui(self):
        base = dict(own_address=4, baud_rate=9600, bw=125, sf=9, subpacket_size=200, rssi_ambient_noise_flag=0,
                    transmitting_power=13, own_channel=0, rssi_byte_flag=1, transmission_method_type=2,
                    wor_cycle=3000, encryption_key=0)
        cases = [dict(base, bw=b, sf=s) for b, s in N._AIR]
        for k, vals in (("own_address", (1, 258, 65535)), ("baud_rate", N._UART), ("subpacket_size", N._SUB),
                        ("rssi_ambient_noise_flag", (0, 1)), ("transmitting_power", N._POWER),
                        ("own_channel", (0, 15, 36)), ("rssi_byte_flag", (0, 1)),
                        ("transmission_method_type", (1, 2)), ("wor_cycle", N._WOR), ("encryption_key", (0, 4660))):
            cases += [dict(base, **{k: v}) for v in vals]
        for c in cases:
            c = {k: str(v) for k, v in c.items()}
            self.assertEqual(N.expected_regs(c).hex(), self._cui(c).hex(), c)
        self.assertEqual(N.expected_regs({k: str(v) for k, v in base.items()}), GOOD)

    def test_bad_values_are_refused(self):
        base = {"own_address": "4", "baud_rate": "9600", "bw": "125", "sf": "9", "subpacket_size": "200",
                "rssi_ambient_noise_flag": "0", "transmitting_power": "13", "own_channel": "0",
                "rssi_byte_flag": "1", "transmission_method_type": "2", "wor_cycle": "3000", "encryption_key": "0"}
        N.expected_regs(base)
        for bad in ({"sf": "12"}, {"own_channel": "99"}, {"bw": "x"}, {"transmitting_power": "20"}):
            with self.assertRaises(ValueError):
                N.expected_regs({**base, **bad})
        with self.assertRaises(ValueError):
            N.expected_regs({})

    def test_address_difference_is_harmless(self):
        self.assertTrue(N.same_radio(bytes([0, 1]) + GOOD[2:], GOOD))
        self.assertFalse(N.same_radio(BLANK, GOOD))
        self.assertIn("チャンネル 15→0", N.radio_diff(BLANK, GOOD))
        self.assertIn("送信電力 未設定→13dBm", N.radio_diff(BLANK, GOOD))


class TextTest(unittest.TestCase):
    def test_set_ini_keeps_other_lines(self):
        t = "# c\n[E220-900JP]\n# sf の説明\nsf=7\nown_address = 1\n\n[GNSS]\nport=/dev/x\n"
        out = N.set_ini_values(t, N.SECTION, {"sf": "9", "own_address": "4", "msg_dedup": "on"})
        self.assertEqual(out, "# c\n[E220-900JP]\n# sf の説明\nsf=9\nown_address=4\nmsg_dedup=on\n\n[GNSS]\nport=/dev/x\n")
        self.assertEqual(N.set_ini_values(out, N.SECTION, {"sf": "9"}), out, "同じ値なら変わらない")
        self.assertIn("[GNSS]\nport=/dev/y", N.set_ini_values("[A]\nx=1\n", "GNSS", {"port": "/dev/y"}))
        self.assertIn("sf=9", N.set_ini_values(t.replace("\n", "\r\n"), N.SECTION, {"sf": "9"}))

    def test_config_txt_filters(self):
        self.assertTrue(N.gpio_low_at_boot(N.effective_lines("gpio=5,6=op,dl\n")))
        self.assertTrue(N.gpio_low_at_boot(N.effective_lines("gpio=5-6=op,dl # x\n")))
        self.assertFalse(N.gpio_low_at_boot(N.effective_lines("[cm5]\ngpio=5,6=op,dl\n")), "Pi 4 に効かない場所")
        self.assertFalse(N.gpio_low_at_boot(N.effective_lines("gpio=5,6=op,dl\ngpio=6=op,dh\n")), "後の行が優先")
        self.assertFalse(N.gpio_low_at_boot(N.effective_lines("#gpio=5,6=op,dl\n")))
        t = N.append_config_lines("[cm5]\ndtoverlay=x\n", ["gpio=5,6=op,dl"])
        self.assertTrue(N.gpio_low_at_boot(N.effective_lines(t)), "[cm5] の後ろに足しても Pi 4 に効く")

    def test_serial_console(self):
        self.assertTrue(N.serial_console("console=serial0,115200 console=tty1"))
        self.assertFalse(N.serial_console("console=tty1 plymouth.ignore-serial-consoles"))

    def test_key_check_matches_the_guide(self):
        self.assertEqual(N.key_sha8(KEY), hashlib.sha256(("group_key_hex=" + KEY).encode()).hexdigest()[:8])


class FleetFileTest(unittest.TestCase):
    def test_fleet_is_usable_and_has_no_secret(self):
        with open(os.path.join(LPWA, "config_code", "fleet.ini"), encoding="utf-8") as f:
            t = f.read()
        self.assertNotRegex(t, r"[0-9a-fA-F]{16,}")
        self.assertNotIn("group_key_hex=", t)
        cp = N.parse_ini(t)
        N.expected_regs({**cp[N.SECTION], "own_address": "1"})
        self.assertFalse([k for s in cp.sections() for k, v in cp.items(s) if "#" in v or ";" in v])


class DoctorTest(Base):
    def test_good_node_is_ok_and_nothing_changes(self):
        self.installed()
        before = self.snapshot()
        self.assertEqual(self.doctor(), N.EXIT_OK, self.pi.text)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(self.pi.active, "サービスは動かし直す")
        self.assertIn("abc1234", self.pi.text)
        self.assertSafe()

    def test_finds_all_of_pi4_problems(self):
        """2026-11-24 の pi4: モード・未設定の E220・古い版で登録・config.txt。"""
        self.installed()
        self.pi.gpio[5], self.pi.gpio[6] = ["ip", "lo", "input"], ["ip", "hi", "input"]
        self.pi.regs = BLANK
        self.pi.unit = UNIT.format(pin="", py=self.paths.venv_py, bridge=self.paths.bridge)
        self.pi.files["/boot/firmware/config.txt"] = "[all]\nenable_uart=1\n"
        self.assertEqual(self.doctor(), N.EXIT_NG)
        for w in ("通常モードでない", "gpio=5,6=op,dl がない", "チャンネル 15→0", "古い版で登録"):
            self.assertIn(w, self.pi.text)
        self.assertSafe()

    def test_no_response(self):
        self.installed()
        self.pi.e220_alive = False
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("応答しない", self.pi.text)
        self.assertTrue(self.pi.active)
        self.assertSafe()

    def test_stopped_service_stays_stopped(self):
        self.installed()
        self.pi.active = False
        self.doctor()
        self.assertFalse(self.pi.active, "止まっていたものを勝手に動かさない")

    def test_pin_held_low(self):
        self.installed()
        self.pi.stuck_low = {5}
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("GPIO5 が High になりません", self.pi.text)
        self.assertEqual(self.pi.e220_writes, 0)
        self.assertSafe()

    def test_other_program(self):
        self.installed()
        self.pi.other_program = "99 python3 mesh_node.py"
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("ほかのプログラム", self.pi.text)
        self.assertNotIn(("pinctrl", "set", "5", "op", "dh"), self.pi.calls)

    def test_interrupt_restores_everything(self):
        self.installed()
        self.pi.interrupt_on_write = True
        with self.assertRaises(KeyboardInterrupt):
            self.doctor()
        self.assertTrue(self.pi.active)
        self.assertFalse(self.pi.serial_open)
        self.assertSafe()

    def test_no_radio_does_not_stop_service(self):
        self.installed()
        self.assertEqual(self.doctor(radio=False), N.EXIT_OK)
        self.assertNotIn(("systemctl", "stop", N.SERVICE), self.pi.calls)

    def test_setting_problems(self):
        self.installed(sf="7")
        self.doctor()
        self.assertIn("sf 7→9", self.pi.text)
        self.installed(group_key_hex=KEY2)
        self.doctor()
        self.assertIn("全台の鍵と違う", self.pi.text)
        self.assertSafe()
        self.installed(own_address="4 # pi4")
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("コメント", self.pi.text)
        self.installed()
        self._put(self.paths.ini, self._get(self.paths.ini) + "msg_dedup=on\n")     # [GNSS] の中に書いてしまった
        self.doctor()
        self.assertIn("msg_dedup が [GNSS] の中にある", self.pi.text)
        self._put(self.paths.ini, "[E220-900JP]\nown_address=1\ngroup_key_hex={0}\ngroup_key_hex={0}\n".format(KEY))
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("DuplicateOptionError", self.pi.text)
        self.assertSafe()

    def test_traffic(self):
        self.installed()
        self.pi.log = "0x0003 が登録済みと違う鍵で名乗っています\n"
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("0x0003", self.pi.text)
        self.assertIn("直近 20 分に 0 回", self.pi.text)

    def test_who_was_heard(self):
        log = recv_log(flood(2), -70) + recv_log(flood(9, 2), -50) + recv_log(flood(4, 2, 3), -80) + recv_log(flood(4, 3), -81)
        heard, both = N.parse_traffic(log, 4)
        self.assertEqual(heard, {2: (2, -50), 3: (2, -81)}, "送信元ではなく、電波を出したノードで数える")
        self.assertEqual(both, {3}, "この Pi（4）の電波を中継したのを直接聞いた相手")
        direct = P.Packet(P.TYPE_ACK, 9, 4, 1, 1, 2, b"y" * 8, P.FLAG_DIRECT, (3, 5))
        self.assertEqual(N.parse_traffic(recv_log(direct.encode()), 4)[0], {3: (1, -60)})
        self.assertEqual(N.parse_traffic(recv_log(P.Packet(P.TYPE_ACK, 9, 4, 1, 2, 2, b"", P.FLAG_DIRECT, (3, 5)).encode()), 4)[0],
                         {9: (1, -60)})
        self.assertEqual(N.parse_traffic(recv_log(R.Ping(6, 4, 1, 1, None).encode(), None), 4)[0], {6: (1, None)})
        self.assertEqual(list(N.parse_traffic(recv_log(flood(1, 2, 3, 5)), 4)[0]), [5], "3 回中継")
        self.assertEqual(N.parse_traffic("[LoRa Recv] 3 bytes: 02\n[LoRa Recv] 2 bytes: ffff\nほか\n", 4), ({}, set()))

    def test_bidirectional_is_shown(self):
        self.installed()
        self.pi.log = recv_log(flood(4, 2), -45)
        self.doctor()
        self.assertIn("0x0002 から直接 1 回（最後 -45 dBm）。相手もこの Pi の電波を受けている", self.pi.text)

    def test_old_unit_still_shows_service_and_key(self):
        self.installed()
        self.pi.unit = UNIT.format(pin="", py=self.paths.venv_py, bridge=self.paths.bridge)
        self.pi.active = False
        os.remove(os.path.join(self.paths.state, "identity.key"))
        self.doctor()
        for w in ("古い版で登録", "サービス： 動いていない", "この Pi の鍵： まだない"):
            self.assertIn(w, self.pi.text)

    def test_stale_process(self):
        self.installed()
        self.pi.started = 1000
        self.doctor()
        self.assertIn("再起動していない", self.pi.text)

    def test_no_ini(self):
        self.assertEqual(self.doctor(), N.EXIT_NG)
        self.assertIn("setting.ini： ない", self.pi.text)


class SetupTest(Base):
    def test_first_time(self):
        pi = self.pi
        pi.files["/boot/firmware/config.txt"] = "[cm5]\ndtoverlay=x\n"
        pi.files["/boot/firmware/cmdline.txt"] = pi.files["/proc/cmdline"] = "console=serial0,115200\n"
        pi.dev = set()
        pi.gpio = {5: ["ip", "lo", "input"], 6: ["ip", "hi", "input"],
                   14: ["ip", "hi", "input"], 15: ["ip", "hi", "input"]}
        pi.regs, pi.unit, pi.active, pi.enabled, pi.bt, pi.venv = BLANK, None, False, False, False, False
        self.assertEqual(self.setup_(7), N.EXIT_REBOOT, pi.text)
        self.assertIn("sudo reboot", pi.text)
        self.assertTrue(N.gpio_low_at_boot(N.effective_lines(pi.files["/boot/firmware/config.txt"])))
        ini = self.ini()
        self.assertEqual((ini["own_address"], ini["node_name"], ini["sf"], ini["msg_dedup"], ini["group_key_hex"]),
                         ("7", "pi7", "9", "off", KEY))
        self.assertEqual(self.ini("GNSS")["port"], "")
        if os.name == "posix":
            self.assertEqual(os.stat(self.paths.ini).st_mode & 0o777, 0o600)
        # 再起動した
        pi.files["/proc/cmdline"] = pi.files["/boot/firmware/cmdline.txt"]
        pi.dev = {"ttyS0"}
        pi.gpio = {5: ["op", "lo", "output"], 6: ["op", "lo", "output"],
                   14: ["a5", "hi", "TXD1"], 15: ["a5", "hi", "RXD1"]}
        self.assertEqual(self.setup_(7), N.EXIT_OK, pi.text)
        self.assertEqual(pi.regs[:6], bytes.fromhex("0007700100c5"))
        self.assertTrue(pi.active and pi.enabled)
        self.assertSafe()
        before = self.snapshot()
        self.assertEqual(self.setup_(7), N.EXIT_OK)
        self.assertEqual(self.snapshot(), before, "2 回目は何も変えない")
        self.assertIn("変更はありませんでした", pi.text)

    def test_second_run_changes_nothing(self):
        self.installed()
        before = self.snapshot()
        self.assertEqual(self.setup_(), N.EXIT_OK, self.pi.text)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "adren-backup")), "変えないなら控えも取らない")

    def test_repairs_pi4(self):
        self.installed(sf="7")
        pi = self.pi
        pi.gpio[5], pi.gpio[6] = ["ip", "lo", "input"], ["ip", "hi", "input"]
        pi.regs = BLANK
        pi.unit = UNIT.format(pin="", py=self.paths.venv_py, bridge=self.paths.bridge)
        pi.files["/boot/firmware/config.txt"] = "[all]\nenable_uart=1\n"
        self.assertEqual(self.setup_(4), N.EXIT_OK, pi.text)
        self.assertEqual(pi.regs, GOOD)
        self.assertEqual(self.ini()["sf"], "9")
        self.assertEqual(self._get(os.path.join(self.paths.state, "identity.key")), "秘密の鍵", "鍵は変えない")
        b = os.path.join(self.tmp, "adren-backup")
        d = os.path.join(b, os.listdir(b)[0])
        self.assertEqual(self._get(os.path.join(d, "state", "identity.key")), "秘密の鍵", "控えに鍵が入っている")
        self.assertIn("sf=7", self._get(os.path.join(d, "setting.ini")))
        self.assertGreaterEqual(pi.restarts, 1)
        self.assertSafe()

    def test_declining_changes_nothing(self):
        self.installed(sf="7")
        before = self.snapshot()
        with self.assertRaises(N.Abort):
            self.setup_(4, yes=False)
        self.assertEqual(self.snapshot(), before)

    def test_wrong_number_is_refused(self):
        self.installed()
        before = self.snapshot()
        with self.assertRaisesRegex(N.Abort, "番号は 4"):
            self.setup_(7)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.setup_(7, change_address=True), N.EXIT_OK)
        self.assertEqual((self.ini()["own_address"], self.ini()["node_name"]), ("7", "pi7"))

    def test_custom_name_is_kept(self):
        self.installed(node_name="避難所A", sf="7")
        self.setup_(4)
        self.assertEqual(self.ini()["node_name"], "避難所A")

    def test_first_time_needs_number(self):
        with self.assertRaisesRegex(N.Abort, "番号を付けて"):
            self.setup_()

    def test_wrong_key_is_refused_before_changes(self):
        before = self.snapshot()
        for bad in (KEY2, "abc", ""):
            self.pi.secret = bad
            with self.assertRaises(N.Abort):
                self.setup_(7)
        self.assertEqual(self.snapshot(), before)
        self.assertSafe()

    def test_key_line_and_key_file(self):
        self.pi.secret = "group_key_hex=" + KEY
        self.setup_(7)
        self.assertEqual(self.ini()["group_key_hex"], KEY)
        os.remove(self.paths.ini)
        f = os.path.join(self.tmp, "member.ini")
        self._put(f, "[E220-900JP]\ngroup_key_hex={}\n".format(KEY))
        self.setup_(7, key_file=f)
        self.assertEqual(self.ini()["group_key_hex"], KEY)
        self.assertSafe()

    def test_gnss(self):
        self.setup_(7, gnss=True)
        self.assertEqual(self.ini("GNSS")["port"], "/dev/ttyAMA5")
        self.assertIn("dtoverlay=uart5", N.effective_lines(self.pi.files["/boot/firmware/config.txt"]))
        self.setup_(7, gnss=False)
        self.assertEqual(self.ini("GNSS")["port"], "")

    def test_interrupt_while_writing(self):
        self.installed()
        self.pi.regs, self.pi.interrupt_on_write = BLANK, True
        with self.assertRaises(KeyboardInterrupt):
            self.setup_()
        self.assertTrue(self.pi.active)
        self.assertEqual(self._get(os.path.join(self.paths.state, "identity.key")), "秘密の鍵")
        self.assertSafe()
        self.pi.interrupt_on_write = False
        self.assertEqual(self.setup_(), N.EXIT_OK, "続きから直せる")
        self.assertEqual(self.pi.regs, GOOD)

    def test_e220_that_does_not_take_the_write(self):
        self.installed()
        self.pi.regs, self.pi.e220_readonly = BLANK, True
        self.assertEqual(self.setup_(), N.EXIT_NG)
        self.assertIn("書き込んだのに変わらない", self.pi.text)
        self.assertSafe()

    def test_e220_no_response_keeps_service_running(self):
        self.installed()
        self.pi.e220_alive = False
        self.assertEqual(self.setup_(), N.EXIT_NG)
        self.assertEqual(self.pi.e220_writes, 0)
        self.assertTrue(self.pi.active)
        self.assertSafe()

    def test_old_os_is_refused(self):
        self.pi.arch = "armv7l"
        with self.assertRaisesRegex(N.Abort, "64-bit"):
            self.setup_(7)

    def test_broken_ini_is_not_overwritten(self):
        self._put(self.paths.ini, "own_address=1\n")
        with self.assertRaisesRegex(N.Abort, "読めません"):
            self.setup_(7)
        self.assertEqual(self._get(self.paths.ini), "own_address=1\n")


if __name__ == "__main__":
    unittest.main()
