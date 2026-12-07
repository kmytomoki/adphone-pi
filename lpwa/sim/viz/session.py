# -*- coding: utf-8 -*-
"""
sim/viz/session.py  ―  画面から少しずつ進め、途中で手を加えられるシミュレーション

run_scenario が最初に全部を予約して最後まで走らせるのに対し、LiveSession は
「指定の時刻まで進める」「いま 1 通送る」「いまノードを止める」を受け付ける。
組み立て（配置・鍵・送信箱・Router の引数）は run_scenario と同じ部品を使う。
"""
from __future__ import annotations

import logging
import random

from mesh import ROUTERS
from mesh.core import NodeContext
from mesh.identity import Identity
from mesh.nodedb import NodeDB

from ..defaults import router_params
from ..faults import FaultSchedule
from ..gateway_harness import _STATE_NAMES, GatewayHarness
from ..metrics import BROADCAST_ADDR, MessageRecord, exp_payload
from ..radio import RadioParams
from ..scenarios import SCENARIOS, _accepts, _restart_factory, _send, _share_keys, choose_relays
from .trace import TraceLog, TracingSimulator

# 方式の名前は docs/research/experiment_plan.md §1.1 に合わせる
METHODS = {
    "M0": {"router": "managed_v2", "store_forward": "off", "hop_limit": 0, "label": "M0 直接通信（中継・ACK なし）"},
    "v1": {"router": "flood_v1", "store_forward": "off", "label": "v1 旧フラッディング"},
    "M1": {"router": "managed_v2", "store_forward": "off", "relays": "k_min", "label": "M1 固定中継"},
    "M1+": {"router": "managed_v2", "store_forward": "off", "relays": "k_plus", "label": "M1+ 冗長度2の中継"},
    "M2": {"router": "managed_v2", "store_forward": "off", "label": "M2 管理型フラッディング"},
    "M3": {"router": "routed_v2", "store_forward": "noretry", "label": "M3 経路制御 + ACK"},
    "M4": {"router": "routed_v2", "store_forward": "on", "label": "M4 M3 + 蓄積転送"},
}
# 研究用の小さなトポロジで中継を許すノード（lpwa/experiments/sim/build_defs.py の E1 と同じ）。
# ほかの構成では choose_relays が配置から選ぶ
SMALL_RELAYS = {
    "line3": {"M1": [2], "M1+": [2]},
    "diamond4": {"M1": [2], "M1+": [2, 3]},
    "ladder6": {"M1": [2, 4], "M1+": [2, 3, 4, 5]},
}
ROLES = ("CLIENT", "ROUTER", "CLIENT_MUTE")
RADIO_FIELDS = ("sf", "tx_power_dbm", "path_loss_exponent", "shadowing_sigma_db",
                "fading_sigma_db", "packet_error_rate")
PAYLOAD_LEN = 30
_NEVER = float("inf")


class ActionError(ValueError):
    """画面の操作を実行できない（理由は利用者に見せる）。"""


def presets() -> list[dict]:
    return [{"name": s.name, "description": s.description} for s in SCENARIOS.values()]


class LiveSession:
    def __init__(self, config: dict | None = None):
        cfg = dict(config or {})
        self.preset = cfg.get("preset", "diamond4")
        if self.preset not in SCENARIOS:
            raise ActionError("構成 {} はありません".format(self.preset))
        scenario = SCENARIOS[self.preset]
        self.method = cfg.get("method", "M3")
        if self.method not in METHODS:
            raise ActionError("方式 {} はありません".format(self.method))
        m = METHODS[self.method]
        self.seed = int(cfg.get("seed", 1))
        self.retry_base = float(cfg.get("retry_base", 300.0))
        self.retry_max = float(cfg.get("retry_max", 3600.0))
        self.store_forward = m["store_forward"]

        radio = dict(cfg.get("radio") or {})
        if "shadowing_sigma_db" not in radio and not scenario.fixed_shadowing:
            radio["shadowing_sigma_db"] = 0.0
        self.params = RadioParams(**{k: radio[k] for k in RADIO_FIELDS if k in radio})

        rng = random.Random(self.seed)
        built = scenario.build(self.params, rng)
        given = cfg.get("positions")
        positions = ({int(a): (float(p[0]), float(p[1])) for a, p in given.items()} if given else built)
        if len(positions) < 2:
            raise ActionError("ノードは 2 台以上にしてください")
        sim_seed = rng.getrandbits(32)
        self.rng = rng                      # 本文・自動送信に使う

        links = cfg["links"] if "links" in cfg else scenario.links
        mask = {frozenset((int(a), int(b))) for a, b in links} if links is not None else None
        self.flows = [tuple(f) for f in cfg.get("flows", scenario.flows)]
        for f in self.flows:
            if f[0] not in positions or f[1] not in positions:
                self.flows = []             # 消したノードを含む流れは捨てる
                break

        router_name = m["router"]
        router_cls = ROUTERS[router_name]
        self.router_name = router_name
        self.announce_sec = cfg.get("announce_sec")     # None なら既定の間隔、0 なら ANNOUNCE を送らない
        self.rparams = router_params(router_name, sf=self.params.sf, announce_sec=self.announce_sec)
        if "hop_limit" in m:
            self.rparams["hop_limit"] = m["hop_limit"]  # 方式で決まっている
        elif router_name != "flood_v1":
            self.rparams["hop_limit"] = int(cfg.get("hop_limit", self.rparams["hop_limit"]))
        else:
            self.rparams["ttl"] = int(cfg.get("hop_limit", self.rparams["ttl"]))

        cmode = cfg.get("cut_mode") or scenario.cut_mode
        wants_roles = _accepts(router_cls, "roles")
        roles = {int(a): r for a, r in (cfg.get("roles") or {}).items() if int(a) in positions}
        if any(r not in ROLES for r in roles.values()):
            raise ActionError("役割は {} のいずれかです".format(" / ".join(ROLES)))
        if wants_roles:
            if "relays" in m:
                self.rparams["role"] = "CLIENT_MUTE"
                if not roles:
                    relays = SMALL_RELAYS.get(self.preset, {}).get(self.method)
                    if relays is None or any(a not in positions for a in relays):
                        medium = TracingSimulator.preview_medium(positions, self.params, sim_seed, mask, cmode)
                        relays = choose_relays(medium, m["relays"], router_cls.reach_hops(self.rparams))
                    roles = {a: "ROUTER" for a in relays}
            self.rparams["roles"] = roles
        self.reach = router_cls.reach_hops(self.rparams)

        self.trace = TraceLog()
        holder: dict = {}
        self._holder = holder
        wants_events = _accepts(router_cls, "on_event")

        def kw_for(ctx: NodeContext) -> dict:
            if not wants_events:
                return dict(self.rparams)
            addr = ctx.address

            def on_event(event: str, info: dict) -> None:
                sim = holder["sim"]
                sim.metrics.on_router_event(addr, event, info, sim.now)
                self.trace.emit("router", sim.now, node=addr, event=event, info=_plain(info))
                if "harness" in holder:
                    holder["harness"].forward_event(addr, event, info)
            return {**self.rparams, "on_event": on_event}

        keyed = bool(cfg.get("prekeyed", scenario.prekeyed))
        keyed = keyed and _accepts(router_cls, "identity") and _accepts(router_cls, "nodedb")
        self.prekeyed = keyed

        def factory(ctx: NodeContext):
            kw = kw_for(ctx)
            if keyed:
                rnd = ctx.random()
                kw["identity"] = Identity.from_seed(bytes(rnd.getrandbits(8) for _ in range(64)))
                kw["nodedb"] = NodeDB()
            return router_cls(ctx, **kw)

        self.sim = TracingSimulator(positions, factory, self.params, seed=sim_seed, mask=mask,
                                    cut_mode=cmode, trace=self.trace)
        holder["sim"] = self.sim
        if keyed:
            _share_keys(self.sim)
        self.harness = None
        if self.store_forward != "off":
            logging.getLogger("mesh.gateway").setLevel(logging.ERROR)
            self.harness = holder["harness"] = GatewayHarness(
                self.sim, self.store_forward, retry_base=self.retry_base, retry_max=self.retry_max)
            self.harness.attach_all()
            on_resend = self.sim.metrics.on_resend

            def traced_resend(key, exp_id, now):
                on_resend(key, exp_id, now)
                self.trace.emit("resend", now, node=key.src, exp=list(exp_id), msg_id=key.msg_id)
            self.sim.metrics.on_resend = traced_resend

        self.restart_factory = _restart_factory(router_cls, kw_for)
        self.faults = FaultSchedule()       # 画面からの切断をここに書いていく
        self.sim.medium.faults = self.faults
        self._seq = 0
        self._talked: set[frozenset[int]] = set()
        self._traffic_gen = 0
        self.traffic = {"on": False, "interval": 30.0}

    # ── 時間を進める ────────────────────────────────────────
    @property
    def now(self) -> float:
        return self.sim.now

    def advance(self, until: float) -> None:
        if until > self.sim.now:
            self.sim.run(until)

    def step(self, max_span: float = 3600.0) -> None:
        self.sim.run_to_next_event(self.sim.now + max_span)

    # ── 送る ────────────────────────────────────────────────
    def send(self, src: int, dest: int) -> None:
        src, dest = int(src), int(dest)
        node = self.sim.nodes.get(src)
        if node is None:
            raise ActionError("ノード {} はありません".format(src))
        if dest != BROADCAST_ADDR and dest not in self.sim.nodes:
            raise ActionError("ノード {} はありません".format(dest))
        if src == dest:
            raise ActionError("送信元と宛先が同じです")
        if not node.alive:
            raise ActionError("ノード {} は停止しています".format(src))
        seq = self._seq
        self._seq += 1
        exp = (0, src, seq)
        body = bytes(self.rng.getrandbits(8) for _ in range(PAYLOAD_LEN))
        payload = exp_payload(0, src, seq, body)
        pair = frozenset((src, dest))
        repeat = dest != BROADCAST_ADDR and pair in self._talked
        if dest != BROADCAST_ADDR:
            self._talked.add(pair)
        self.trace.emit("send", self.sim.now, exp=list(exp), src=src, dest=dest, len=len(payload))
        _send(self.sim, src, dest, payload, repeat, False, exp, self.harness)

    def set_traffic(self, on: bool, interval: float | None = None) -> None:
        """平均 interval 秒ごとに（指数分布で）送り続ける。流れがなければ生きているノードから選ぶ。"""
        if interval is not None:
            if interval <= 0:
                raise ActionError("送信間隔は正の値にしてください")
            self.traffic["interval"] = float(interval)
        self.traffic["on"] = bool(on)
        self._traffic_gen += 1
        if on:
            self._schedule_traffic(self._traffic_gen)

    def _schedule_traffic(self, gen: int) -> None:
        delay = self.rng.expovariate(1.0 / self.traffic["interval"])

        def fire():
            if gen != self._traffic_gen:
                return
            pair = self._pick_flow()
            if pair is not None:
                self.send(*pair)
            self._schedule_traffic(gen)
        self.sim.schedule(self.sim.now + delay, fire)

    def _pick_flow(self) -> tuple[int, int] | None:
        alive = [a for a, n in self.sim.nodes.items() if n.alive]
        flows = [f for f in self.flows if f[0] in alive]
        if flows:
            return self.rng.choice(flows)
        if self.flows or len(alive) < 2:
            return None                     # 決まった流れの送信元が止まっている間は送らない
        src = self.rng.choice(alive)
        return src, self.rng.choice([a for a in self.sim.nodes if a != src])

    # ── 障害 ────────────────────────────────────────────────
    def stop_node(self, addr: int) -> None:
        node = self._node(addr)
        if node.alive:
            node.kill()
            self.sim.metrics.on_node_event("stop", node.address, self.sim.now)
            self.trace.emit("node", self.sim.now, node=node.address, state="stop")

    def start_node(self, addr: int) -> None:
        node = self._node(addr)
        if node.alive:
            return
        old = node.router
        router = self.restart_factory(node, old)
        self.sim.retired_routers.append(old)
        node.revive(router)
        self.sim.metrics.on_node_event("restart", node.address, self.sim.now)
        self.trace.emit("node", self.sim.now, node=node.address, state="start")
        for hook in self.sim.restart_hooks:
            hook(node)

    def cut_link(self, a: int, b: int, duration: float | None = None) -> None:
        a, b = self._node(a).address, self._node(b).address
        if a == b:
            raise ActionError("同じノードのあいだにリンクはありません")
        if self.link_is_cut(a, b):
            return
        now = self.sim.now
        self.faults.add_down(a, b, now, _NEVER)
        self.trace.emit("link", now, a=min(a, b), b=max(a, b), state="cut")
        if self.sim.metrics.fault_start is None:
            self.sim.metrics.fault_start = now
        if duration is not None:
            self.sim.schedule(now + float(duration), lambda: self.restore_link(a, b))

    def restore_link(self, a: int, b: int) -> None:
        a, b = self._node(a).address, self._node(b).address
        if not self.link_is_cut(a, b):
            return
        now = self.sim.now
        spans = self.faults._down[frozenset((a, b))]
        spans[-1] = (spans[-1][0], now)
        self.trace.emit("link", now, a=min(a, b), b=max(a, b), state="up")

    def link_is_cut(self, a: int, b: int) -> bool:
        spans = self.faults.down_spans(a, b)
        return bool(spans) and spans[-1][1] == _NEVER

    def isolate(self, addr: int, duration: float | None = None) -> None:
        """ノードと他の全ノードのあいだを切る（宛先が丸ごと孤立する途絶）。"""
        node = self._node(addr)
        for b in self.sim.nodes:
            if b != node.address and not self.sim.medium.masked(node.address, b):
                self.cut_link(node.address, b, duration)

    def rejoin(self, addr: int) -> None:
        node = self._node(addr)
        for b in self.sim.nodes:
            if b != node.address:
                self.restore_link(node.address, b)

    # ── 配置と配線 ──────────────────────────────────────────
    def move_node(self, addr: int, x: float, y: float) -> None:
        self.sim.medium.move(self._node(addr).address, float(x), float(y))

    def toggle_wire(self, a: int, b: int) -> None:
        """リンクを手で足す・外す。距離で決まる状態から始めたら、今届くリンクを初期の配線にする。"""
        medium = self.sim.medium
        a, b = self._node(a).address, self._node(b).address
        if a == b:
            raise ActionError("同じノードは配線できません")
        if medium.mask is None:
            medium.mask = {frozenset((x, y)) for x in medium.positions for y in medium.neighbors(x)}
        pair = frozenset((a, b))
        medium.mask ^= {pair}

    def clear_wires(self) -> None:
        self.sim.medium.mask = None

    def set_role(self, addr: int, role: str) -> None:
        node = self._node(addr)
        if role not in ROLES:
            raise ActionError("役割は {} のいずれかです".format(" / ".join(ROLES)))
        if "roles" not in self.rparams:
            raise ActionError("この方式には役割がありません")
        self.rparams["roles"][node.address] = role     # 再起動のあとも同じ役割にする
        node.router.role = role

    def _node(self, addr):
        node = self.sim.nodes.get(int(addr))
        if node is None:
            raise ActionError("ノード {} はありません".format(addr))
        return node

    # ── 画面に渡す状態 ──────────────────────────────────────
    def config(self) -> dict:
        medium = self.sim.medium
        return {
            "preset": self.preset, "method": self.method, "seed": self.seed,
            "radio": {k: getattr(self.params, k) for k in RADIO_FIELDS},
            "positions": {str(a): list(p) for a, p in medium.positions.items()},
            "links": sorted(sorted(l) for l in medium.mask) if medium.mask is not None else None,
            "flows": [list(f) for f in self.flows],
            "roles": {str(a): r for a, r in self.rparams.get("roles", {}).items()},
            "prekeyed": self.prekeyed, "retry_base": self.retry_base, "retry_max": self.retry_max,
            "hop_limit": self.rparams.get("hop_limit", self.rparams.get("ttl")),
            "cut_mode": medium.cut_mode, "announce_sec": self.announce_sec,
        }

    def snapshot(self) -> dict:
        medium, p = self.sim.medium, self.params
        floor = p.sensitivity - 3 * p.fading_sigma_db
        addrs = sorted(medium.positions)
        links = []
        for i, a in enumerate(addrs):
            for b in addrs[i + 1:]:
                wired = medium.mask is not None and frozenset((a, b)) in medium.mask
                if medium.masked(a, b):
                    continue
                rssi = medium.mean_rssi(a, b)
                if rssi < floor and not wired:
                    continue
                links.append({"a": a, "b": b, "rssi": round(rssi, 1),
                              "margin": round(rssi - p.sensitivity, 1), "wired": wired,
                              "cut": self.link_is_cut(a, b)})
        roles_on = "roles" in self.rparams
        return {
            "t": self.sim.now,
            "nodes": [{"addr": a, "x": medium.positions[a][0], "y": medium.positions[a][1],
                       "alive": self.sim.nodes[a].alive,
                       "role": self.sim.nodes[a].router.role if roles_on else None}
                      for a in addrs],
            "links": links, "wired": medium.mask is not None,
            "range_m": p.nominal_range_m(margin_db=0.0), "sensitivity": p.sensitivity,
            "airtime_30b": p.airtime(PAYLOAD_LEN + 40),
            "traffic": dict(self.traffic), "method_label": METHODS[self.method]["label"],
            "router": self.router_name, "store_forward": self.store_forward,
            "config": self.config(),
        }

    def node_detail(self, addr: int) -> dict:
        node = self._node(addr)
        router = node.router
        now = self.sim.now
        detail: dict = {
            "addr": node.address, "alive": node.alive, "restarts": node.gen, "t": now,
            "router": getattr(router, "name", ""), "role": getattr(router, "role", None),
            "queue": len(node._txq),
            "airtime_total": self.sim.metrics.airtime_by_node.get(node.address, 0.0),
            "reach": sorted(self.sim.medium.neighbors(node.address)),
        }
        stats = getattr(router, "stats", None)
        if stats is not None:
            names = [n for n in dir(stats) if not n.startswith("_") and isinstance(getattr(stats, n), int)]
            detail["stats"] = {n: getattr(stats, n) for n in names if getattr(stats, n)}
        db = getattr(router, "nodedb", None)
        if db is not None:
            detail["neighbors"] = [{"addr": a, "rssi": n.rssi, "age": now - n.last_heard}
                                   for a, n in sorted(db.neighbors.items())]
            detail["known_keys"] = sorted(db.nodes)
        links = getattr(router, "links", None)
        if links is not None:
            detail["link_table"] = [{"a": a, "b": b, "q": round(v, 1), "age": now - t, "failed": v < 0}
                                    for (a, b), (v, t) in sorted(links._q.items())]
            detail["routes"] = [{"dest": d, "path": list(path) if path is not None else None}
                                for d in sorted(self.sim.nodes) if d != node.address
                                for path in [router.route_for(d)]]
            detail["budget_used"] = router.budget_used()
            detail["budget"] = router.airtime_budget
        if self.harness is not None and node.address in self.harness.stores:
            rows = self.harness.stores[node.address].db.execute(
                "SELECT dest, state, retries, next_try_at, created_at FROM outbox ORDER BY id DESC LIMIT 20"
            ).fetchall()
            detail["outbox"] = [{"dest": d, "state": _STATE_NAMES.get(s, str(s)), "retries": r,
                                 "next_try_in": (n - now) if n is not None else None, "age": now - c}
                                for d, s, r, n, c in rows]
        return detail

    def summary(self) -> dict:
        return self.sim.metrics.summary(duration=max(self.sim.now, 1e-9), ttl=self.reach)


def _plain(info: dict) -> dict:
    """JSON にできる形にする（鍵などのバイト列は見せない）。"""
    out = {}
    for k, v in info.items():
        if isinstance(v, (bytes, bytearray)):
            continue
        out[k] = list(v) if isinstance(v, (tuple, set, frozenset)) else v
    return out


__all__ = ["LiveSession", "ActionError", "METHODS", "ROLES", "presets", "MessageRecord"]
