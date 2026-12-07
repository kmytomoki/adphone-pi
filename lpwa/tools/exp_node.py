#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/exp_node.py  ―  実験用ノード（BLE なし。docs/research/implementation_tasks.md P0-4）

実験の設定（JSON, tools/exp_common.py）に従って M0〜M4 のどれかで起動し、決まった送信
スケジュールで実験 ID 入りのメッセージを送り、ログ（mesh/explog.py）を書いて終わる。
全ノードで同じ設定ファイルを使い、各ノードは setting.ini の own_address に当たる部分だけを行う。

    cd Raspberry/lpwa
    sudo systemctl stop adphone-bridge          # ブリッジと同じシリアルを使うので止めておく
    python3 tools/exp_node.py --config experiments/examples/T1-M2.json --log-dir ~/explog
    python3 tools/exp_node.py --config ... --dry-run --address 1   # 無線を開かずに確認（PC でも可）

**実証・訓練で使う機材では使わない**（docs/hardware/productization/test_plan.md のルール）。

流れ:
    起動 → ANNOUNCE を送る → （warmup の後）基準時刻から送信スケジュールどおりに送る
    → 最後の送信 + drain で終わる。同じ run_id で起動し直したら、過ぎた時刻の分は送らない
    （"skipped" に記録）。送信箱（M3 / M4）は同じファイルを開き直して、残っていた分を送り直す。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mesh import packet as P  # noqa: E402
from mesh.config import MeshConfig, load_mesh_config, make_router_factory  # noqa: E402
from mesh.core import Delivery, MessageKey  # noqa: E402
from mesh.explog import ExpLog, LoggingStore, parse_exp_id, redact_setting  # noqa: E402
from mesh.gateway import MeshGateway  # noqa: E402
from mesh.linkfilter import FilteredPort  # noqa: E402
from mesh.realtime import RealtimeNode  # noqa: E402
from tools.exp_common import (ExpConfig, Send, compile_topology, estimate_origin_airtime,  # noqa: E402
                              exp_body, load_exp_config, make_schedule, method_settings,
                              msg_chunks, outbox_params, run_horizon, topology_warnings)

log = logging.getLogger("exp_node")

BRIDGE_SERVICE = "adphone-bridge"
BUDGET_WARN_RATIO = 0.5


class _AnnounceWatch:
    """RadioPort を包み、受け取った ANNOUNCE の送信元を知らせる（今回の起動で鍵・役割が届いたか）。"""

    def __init__(self, port, on_announce):
        self._port = port
        self._on_announce = on_announce
        self.address = getattr(port, "address", None)

    def send(self, pkt: bytes) -> None:
        self._port.send(pkt)

    def recv(self, timeout: float):
        pkt = self._port.recv(timeout)
        if pkt and len(pkt) >= P.HEADER_SIZE and pkt[0] == P.VERSION and pkt[1] == P.TYPE_ANNOUNCE:
            try:
                self._on_announce(P.Packet.decode(pkt).src)
            except P.PacketError:
                pass
        return pkt

    @property
    def last_rssi(self):
        return self._port.last_rssi


class _Tap:
    """MeshGateway に渡す Router の代わり。送信のたびに実験 ID とメッシュの鍵の対応を記録する。"""

    def __init__(self, owner: "ExperimentNode"):
        self._owner = owner

    def send(self, dest: int, payload: bytes) -> MessageKey:
        key = self._owner.router.send(dest, payload)
        exp = parse_exp_id(payload)
        if exp is not None:
            resend = exp in self._owner.submitted
            self._owner.submitted.add(exp)
            self._owner.explog.submit(exp, dest, key, resend=resend)
        return key

    def __getattr__(self, name):
        return getattr(self._owner.router, name)


class ExperimentNode:
    """1 台分の実験。無線（RadioPort）と時計を外から渡す（テストでは偽の無線と時計）。"""

    def __init__(self, port, cfg: ExpConfig, mc: MeshConfig, log_dir: str,
                 clock=time.monotonic, wall=time.time, rng=None, setting_text: str | None = None):
        self.cfg = cfg
        self.addr = mc.address
        self._wall = wall
        self.settings = method_settings(cfg, self.addr)
        self.mc = replace(mc, routing=self.settings["routing"], hop_limit=self.settings["hop_limit"],
                          role=self.settings["role"])
        self.run_dir = os.path.join(log_dir, cfg.run_id)
        self.explog = ExpLog(os.path.join(self.run_dir, "{}.jsonl".format(self.addr)), self.addr,
                             cfg.run_id, sf=mc.sf, bw_hz=mc.bw_hz, wall=wall, mono=clock,
                             program="exp_node", method=cfg.method, condition=cfg.condition,
                             settings=self.settings,
                             exp_config=cfg.to_dict(), routing=self.mc.routing, role=self.mc.role,
                             setting_ini=setting_text)
        self.peers = set(cfg.peers_of(self.addr))
        self.heard: set[int] = set()
        self.submitted: set[tuple[int, int, int]] = set()
        self.finished = False
        self._ready_logged = False
        self._app_id = 0
        self.gateway: MeshGateway | None = None
        self.base = self._base_time()

        # 論理的なリンク遮断（P1-1）: E220Port → FilteredPort → _AnnounceWatch → RealtimeNode
        self.filter: FilteredPort | None = None
        if cfg.topology:
            allowed, schedule = compile_topology(cfg, self.base, run_horizon(cfg, self.base))
            port = self.filter = FilteredPort(port, self.addr, allowed, schedule, clock=wall,
                                              explog=self.explog)
            self._note_topology(allowed, schedule)

        factory, self.identity, self.nodedb = make_router_factory(
            self.mc, on_event=self.explog.wrap_event(self._on_event))
        self.node = RealtimeNode(_AnnounceWatch(port, self._on_announce), factory, address=self.addr,
                                 on_deliver=self._on_deliver, clock=clock, rng=rng,
                                 explog=self.explog)
        self.router = self.node.router
        if self.settings["store_forward"] != "off":
            ob = outbox_params(cfg, self.settings["store_forward"])
            store = LoggingStore(self.explog, os.path.join(self.run_dir, "store-{}.db".format(self.addr)),
                                 hold_sec=ob["hold_sec"])
            self.gateway = MeshGateway(self.node, _Tap(self), store, notify=lambda chunk: None,
                                       retry_base=ob["retry_base"], retry_max=ob["retry_max"], wall=wall)
        self.explog.attach(self.node)

    # ── 起動 ────────────────────────────────────────────────
    def start(self) -> None:
        if self.gateway is not None:
            self.gateway.start()        # 起動し直したときは Store.recover() で送り直しに回る
        self.router.announce()          # 今回の方式の役割を隣に伝える
        base = self.base
        now = self._wall()
        schedule = make_schedule(self.cfg)
        own = [s for s in schedule if s.src == self.addr]
        skipped = []
        for s in own:
            at = base + s.offset
            if at < now:
                skipped.append(s.seq)
            else:
                self.node.call_later(at - now, lambda s=s: self._send(s))
        end = base + schedule[-1].offset + self.cfg.drain
        self.explog.note("schedule", base=base, end=end, own=[s.seq for s in own],
                         peers=sorted(self.peers))
        if skipped:
            # 再起動の前（止まっていた間を含む）に送るはずだったもの。送らない
            self.explog.note("skipped", seqs=skipped)
            log.warning("[EXP] 過ぎた時刻の %d 件は送りません（再起動）: %s", len(skipped), skipped)
        self.node.call_later(max(0.0, base - now), self._check_ready)
        self.node.call_later(max(0.0, end - now), self._finish)
        log.info("[EXP] %s  方式=%s  役割=%s  経路=%s  hop_limit=%d  送信 %d 件  開始まで %.0f 秒  終了まで %.0f 秒",
                 self.cfg.run_id, self.cfg.method, self.mc.role, self.mc.routing, self.mc.hop_limit,
                 len(own) - len(skipped), max(0.0, base - now), max(0.0, end - now))

    def _note_topology(self, allowed, schedule) -> None:
        nodes = self.cfg.all_nodes()
        neighbors = [b for b in nodes if b != self.addr
                     and (allowed is None or frozenset((self.addr, b)) in allowed)]
        outages = {b: schedule.down_spans(self.addr, b) for b in neighbors} if schedule else {}
        self.explog.note("topology", neighbors=neighbors, cut_mode="filter", base=self.base,
                         outages={str(b): s for b, s in outages.items() if s})
        for w in topology_warnings(self.cfg):
            log.warning("[EXP] %s", w)

    def _base_time(self) -> float:
        """送信の基準時刻。設定になければ最初の起動で決めて run_dir に残す（再起動しても同じ）。"""
        if self.cfg.start_at is not None:
            return float(self.cfg.start_at)
        path = os.path.join(self.run_dir, "base-{}.json".format(self.addr))
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return float(json.load(f)["base"])
        base = self._wall() + self.cfg.warmup
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"base": base}, f)
        return base

    # ── ANNOUNCE（今回の起動で鍵・役割が届いたか） ─────────
    def _on_announce(self, src: int) -> None:
        self.heard.add(src)
        if not self._ready_logged and self.peers <= self.heard:
            self._ready_logged = True
            self.explog.note("ready", complete=True, heard=sorted(self.heard), missing=[])

    def _check_ready(self) -> None:
        if self._ready_logged:
            return
        self._ready_logged = True
        missing = sorted(self.peers - self.heard)
        self.explog.note("ready", complete=False, heard=sorted(self.heard), missing=missing)
        log.warning("[EXP] 送信開始の時点で ANNOUNCE が届いていない相手: %s"
                    "（隣の役割が前の試行のままの可能性）", missing)

    # ── 送信 ────────────────────────────────────────────────
    def _send(self, s: Send) -> None:
        payload = exp_body(self.cfg, s)
        exp = parse_exp_id(payload)
        if self.gateway is not None:
            self._app_id += 1
            for chunk in msg_chunks(self._app_id, s.dest, payload):
                self.gateway.on_ble_write(chunk)
            if exp not in self.submitted:      # 送信箱が送れなかった（Router が例外を出した）
                self.explog.submit(exp, s.dest, None)
            return
        try:
            key = self.router.send(s.dest, payload)
        except (ValueError, P.PacketError) as e:
            log.warning("[EXP] 送れません（seq=%d）: %s", s.seq, e)
            key = None
        self.submitted.add(exp)
        self.explog.submit(exp, s.dest, key)

    # ── Router からのイベント・配送 ─────────────────────────
    def _on_event(self, event: str, info: dict) -> None:
        if self.gateway is not None:
            self.gateway.on_event(event, info)

    def _on_deliver(self, d: Delivery) -> None:
        if self.gateway is not None:
            self.gateway.on_deliver(d)

    # ── 終了 ────────────────────────────────────────────────
    def _finish(self) -> None:
        self.close()

    def close(self) -> None:
        if not self.finished:
            self.finished = True
            if self.filter is not None:
                self.explog.note("filter", **self.filter.counters)
            self.explog.close()


def bridge_active(run=subprocess.run) -> bool:
    """ブリッジ（systemd の adphone-bridge）が動いているか。systemctl がなければ False。"""
    try:
        return run(["systemctl", "is-active", "--quiet", BRIDGE_SERVICE], timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _describe(cfg: ExpConfig, addr: int, sf: int, bw_hz: int, budget: float | None) -> list[str]:
    st = method_settings(cfg, addr)
    own = [s for s in make_schedule(cfg) if s.src == addr]
    est = estimate_origin_airtime(cfg, addr, sf, bw_hz)
    lines = ["run_id={}  方式={}  自ノード={}".format(cfg.run_id, cfg.method, addr),
             "設定: routing={routing}  hop_limit={hop_limit}  role={role}  送信箱={store_forward}".format(**st),
             "ANNOUNCE を待つ相手: {}".format(cfg.peers_of(addr)),
             "自分が送る {} 件（全体 {} 件）:".format(len(own), cfg.messages)]
    lines += ["  seq={:3d}  +{:8.1f} 秒  → {}".format(s.seq, s.offset, s.dest) for s in own]
    lines.append("自分のメッセージだけの送信時間の見積もり: {:.1f} 秒/時（中継・再送・ACK を含まない下限）"
                 .format(est))
    if cfg.topology:
        allowed, sched = compile_topology(cfg, 0.0, run_horizon(cfg, 0.0))
        nb = [b for b in cfg.all_nodes() if b != addr and (allowed is None or frozenset((addr, b)) in allowed)]
        lines.append("論理的なリンク遮断: 隣 = {}{}".format(nb, "（全員）" if allowed is None else ""))
        for b in nb:      # トポロジにないリンクの途絶は意味がないので出さない
            for t0, t1 in (sched.down_spans(addr, b) if sched else []):
                lines.append("  {}–{} の途絶: 送信開始から +{:.1f}〜+{:.1f} 秒".format(addr, b, t0, t1))
        lines += ["警告: " + w for w in topology_warnings(cfg)]
    if budget and est > BUDGET_WARN_RATIO * budget:
        lines.append("警告: 送信予算 {:.0f} 秒/時の {:.0f}% を超えています".format(budget, BUDGET_WARN_RATIO * 100))
    return lines


def main(argv: list[str] | None = None, bridge_check=bridge_active) -> int:
    ap = argparse.ArgumentParser(prog="tools/exp_node.py", description="ADREN 実験用ノード（BLE なし）")
    ap.add_argument("--config", required=True, help="実験の設定（JSON）")
    ap.add_argument("--log-dir", default=os.path.expanduser("~/explog"),
                    help="ログの置き場所（<log-dir>/<run_id>/<addr>.jsonl）")
    ap.add_argument("--setting", help="setting.ini のパス（環境変数 ADREN_LPWA_CONFIG と同じ）")
    ap.add_argument("--dry-run", action="store_true", help="無線を開かずに、設定と送信スケジュールを表示する")
    ap.add_argument("--address", type=int, help="--dry-run で、setting.ini を読まずにこのアドレスとして表示する")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    cfg = load_exp_config(args.config)
    if args.setting:
        os.environ["ADREN_LPWA_CONFIG"] = args.setting

    if args.dry_run and args.address is not None:
        print("\n".join(_describe(cfg, args.address, 7, 125_000, None)))
        return 0
    if not args.dry_run and bridge_check():
        log.error("[EXP] ブリッジ（%s）が動いています。同じシリアルを使うので、"
                  "先に sudo systemctl stop %s で止めてください", BRIDGE_SERVICE, BRIDGE_SERVICE)
        return 2

    import lora_e220_b   # setting.ini を読む（シリアルは最初の送受信で開く）
    mc = load_mesh_config(lora_e220_b.load_config_parser(), lora_e220_b.CONFIG_PATH)
    mc.address = lora_e220_b.SELF_ADDRESS
    print("\n".join(_describe(cfg, mc.address, mc.sf, mc.bw_hz, mc.airtime_budget)))
    if args.dry_run:
        return 0
    if estimate_origin_airtime(cfg, mc.address, mc.sf, mc.bw_hz) > BUDGET_WARN_RATIO * mc.airtime_budget:
        log.warning("[EXP] 自分のメッセージだけで送信予算の %.0f%% を超えます。設定を見直してください",
                    BUDGET_WARN_RATIO * 100)

    try:
        with open(lora_e220_b.CONFIG_PATH, encoding="utf-8") as f:
            setting_text = redact_setting(f.read())
    except OSError:
        setting_text = None
    from mesh.realtime import E220Port
    en = ExperimentNode(E220Port(), cfg, mc, os.path.expanduser(args.log_dir), setting_text=setting_text)
    log.info("[EXP] ログ: %s", en.explog.path)
    stopping = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.append(True))
    en.start()
    while not en.finished and not stopping:
        try:
            en.node.poll(0.2)
        except Exception as e:     # 1 パケットの異常でループを止めない
            log.exception("[EXP] ループでエラー: %s", e)
    en.close()
    log.info("[EXP] 終了しました（%s）", "中断" if stopping else "完了")
    return 0


if __name__ == "__main__":
    sys.exit(main())
