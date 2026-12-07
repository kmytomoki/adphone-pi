# -*- coding: utf-8 -*-
"""
tools/exp_common.py  ―  実験の設定・方式・送信スケジュール（実機とシミュレーションで共通）

無線には触らない。tools/exp_node.py（実機）と、シミュレーション（P1-5 で対応）から使う。
設定の書き方は experiments/README.md、方式の定義は docs/research/experiment_plan.md §1.1。

    {"run_id": "E1-T2-M2-r01", "run_no": 1, "method": "M2",
     "flows": [[1, 4]], "messages": 20, "mean_interval": 30, "payload_len": 30,
     "schedule_seed": 1, "warmup": 120, "drain": 120}
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field, fields

from mesh import bleproto as B
from mesh.airtime import lora_airtime
from mesh.explog import EXP_ID_LEN, exp_payload
from mesh.identity import DATA_OVERHEAD
from mesh.packet import HEADER_SIZE

METHODS = ("M0", "M1", "M1+", "M2", "M3", "M4")

# 送り直さないときの間隔（秒）。sim/gateway_harness.py と同じ考え方
NEVER = 1e15

# スマホ側の BLE の stream（Pi → スマホは bleproto.PI_STREAM）
APP_STREAM = 1

_E220_OVERHEAD = 7 + 3     # 外層フレーム + Fixed Mode ヘッダ（mesh/router.py と同じ）


@dataclass
class ExpConfig:
    run_id: str
    run_no: int
    method: str
    flows: list[tuple[int, int]]
    messages: int = 20
    mean_interval: float = 30.0
    payload_len: int = 30
    schedule_seed: int = 1
    relays: list[int] = field(default_factory=list)   # M1 / M1+ で中継を許すノード
    peers: list[int] = field(default_factory=list)    # ANNOUNCE を待つ相手（空なら flows と relays から）
    warmup: float = 120.0
    drain: float = 120.0
    start_at: float | None = None     # 送信の基準時刻（時計の秒）。None なら起動から warmup 後
    hop_limit: int = 3
    outbox: dict = field(default_factory=dict)        # retry_base / retry_max / hold_sec（M4）
    # 論理的なリンク遮断（P1-1, mesh/linkfilter.py）。空ならなし:
    #   {"links": [[1, 2], [2, 3]], "outages": [sim/faults.py の書き方], "seed": 1, "cut_mode": "filter"}
    topology: dict = field(default_factory=dict)
    condition: str | None = None      # 条件の名前（例 "E1-T2-M2-stop"）。分析で試行をまとめるのに使う

    def topology_links(self) -> list[tuple[int, int]] | None:
        links = self.topology.get("links")
        return None if links is None else [tuple(int(x) for x in l) for l in links]

    def all_nodes(self) -> list[int]:
        nodes = {a for f in self.flows for a in f} | set(self.relays) | set(self.peers)
        for link in self.topology_links() or []:
            nodes |= set(link)
        return sorted(nodes)

    def peers_of(self, addr: int) -> list[int]:
        return [a for a in (self.peers or self.all_nodes()) if a != addr]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Send:
    offset: float     # 基準時刻からの秒
    src: int
    dest: int
    seq: int          # 試行の中の通し番号（実験 ID に入る）


def parse_exp_config(data: dict) -> ExpConfig:
    known = {f.name for f in fields(ExpConfig)}
    unknown = set(data) - known
    if unknown:
        raise ValueError("実験の設定に知らない項目があります: {}".format(", ".join(sorted(unknown))))
    for key in ("run_id", "run_no", "method", "flows"):
        if key not in data:
            raise ValueError("実験の設定に {} がありません".format(key))
    cfg = ExpConfig(**{**data, "flows": [tuple(int(x) for x in f) for f in data["flows"]],
                       "relays": [int(a) for a in data.get("relays", [])],
                       "peers": [int(a) for a in data.get("peers", [])]})
    if cfg.method not in METHODS:
        raise ValueError("method は {} のいずれか（現在 {}）".format("/".join(METHODS), cfg.method))
    if not cfg.flows or any(len(f) != 2 or f[0] == f[1] for f in cfg.flows):
        raise ValueError("flows は [[送信元, 宛先], ...] で、送信元と宛先は別のノード")
    if cfg.payload_len < EXP_ID_LEN:
        raise ValueError("payload_len は {} 以上（実験 ID を埋め込むため）".format(EXP_ID_LEN))
    if cfg.method in ("M1", "M1+") and not cfg.relays:
        raise ValueError("{} では relays（中継を許すノード）が要ります".format(cfg.method))
    if cfg.messages < 1 or cfg.mean_interval <= 0:
        raise ValueError("messages は 1 以上、mean_interval は正の値")
    unknown_ob = set(cfg.outbox) - {"retry_base", "retry_max", "hold_sec"}
    if unknown_ob:
        raise ValueError("outbox に知らない項目があります: {}".format(", ".join(sorted(unknown_ob))))
    _check_topology(cfg)
    return cfg


def _check_topology(cfg: ExpConfig) -> None:
    topo = cfg.topology
    if not topo:
        return
    unknown = set(topo) - {"links", "outages", "seed", "cut_mode"}
    if unknown:
        raise ValueError("topology に知らない項目があります: {}".format(", ".join(sorted(unknown))))
    if topo.get("cut_mode", "filter") != "filter":
        raise ValueError("実機の topology の cut_mode は filter だけ（受信側で捨てる）")
    links = topo.get("links")
    if links is not None:
        for link in links:
            if len(link) != 2 or int(link[0]) == int(link[1]):
                raise ValueError("topology.links は [[a, b], ...]（a と b は別のノード）: {!r}".format(link))
    from sim.faults import NodeStop, load_faults
    faults = load_faults(topo.get("outages", []))
    if any(isinstance(f, NodeStop) for f in faults):
        raise ValueError("topology.outages に node_stop は書けません（ノードの停止は実験用ノードを止めて起動し直す）")
    # 宛先の解決（"isolate:N"・知らないノード）もここで確かめる
    compile_topology(cfg, base=0.0, horizon=cfg.mean_interval * cfg.messages * 10 + cfg.drain)


def compile_topology(cfg: ExpConfig, base: float, horizon: float):
    """(届いてよいリンク or None, 途絶の時刻表 or None)。時刻表は sim/faults.py で作る。

    base は送信の基準時刻（シミュレータの「ウォームアップの終わり」と同じ意味）。同じ種なら
    ランダムな断続もシミュレーションと同じ時刻になる。
    """
    from sim.faults import compile_faults, load_faults
    if not cfg.topology:
        return None, None
    nodes = cfg.all_nodes()
    links = cfg.topology_links()
    allowed = None if links is None else {frozenset(l) for l in links}

    def neighbors(a: int) -> list[int]:
        return [b for b in nodes if b != a and (allowed is None or frozenset((a, b)) in allowed)]

    faults = load_faults(cfg.topology.get("outages", []))
    if not faults:
        return allowed, None
    seed = cfg.topology.get("seed", cfg.schedule_seed)
    schedule = compile_faults(faults, nodes, neighbors, lambda n, ex: None, base=base,
                              horizon=horizon, seed=seed)
    return allowed, schedule


def run_horizon(cfg: ExpConfig, base: float) -> float:
    """試行の終わりの時刻（最後の送信 + drain）。"""
    return base + make_schedule(cfg)[-1].offset + cfg.drain


def topology_warnings(cfg: ExpConfig) -> list[str]:
    """topology.links で、送信元から宛先へ届く道がない流れ（M0 の確認などで意図的なこともある）。"""
    links = cfg.topology_links()
    if links is None:
        return []
    adj: dict[int, set[int]] = {}
    for a, b in links:
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    out = []
    for src, dest in cfg.flows:
        seen, stack = {src}, [src]
        while stack:
            for b in adj.get(stack.pop(), ()):
                if b not in seen:
                    seen.add(b)
                    stack.append(b)
        if dest not in seen:
            out.append("topology.links では {} から {} へ届く道がありません".format(src, dest))
    return out


def load_exp_config(path: str) -> ExpConfig:
    with open(path, encoding="utf-8") as f:
        return parse_exp_config(json.load(f))


def method_settings(cfg: ExpConfig, addr: int) -> dict:
    """方式ごとの MeshConfig の上書きと送信箱のモード（experiment_plan.md §1.1）。"""
    m = cfg.method
    if m == "M0":
        return {"routing": "flood", "hop_limit": 0, "role": "CLIENT", "store_forward": "off"}
    if m in ("M1", "M1+"):
        return {"routing": "flood", "hop_limit": cfg.hop_limit,
                "role": "ROUTER" if addr in cfg.relays else "CLIENT_MUTE", "store_forward": "off"}
    if m == "M2":
        return {"routing": "flood", "hop_limit": cfg.hop_limit, "role": "CLIENT", "store_forward": "off"}
    return {"routing": "routed", "hop_limit": cfg.hop_limit, "role": "CLIENT",
            "store_forward": "noretry" if m == "M3" else "on"}


def outbox_params(cfg: ExpConfig, store_forward: str) -> dict:
    """MeshGateway の retry_base / retry_max と Store の hold_sec。"""
    if store_forward == "noretry":
        return {"retry_base": NEVER, "retry_max": NEVER, "hold_sec": cfg.outbox.get("hold_sec", 24 * 3600)}
    return {"retry_base": cfg.outbox.get("retry_base", 300.0),
            "retry_max": cfg.outbox.get("retry_max", 3600.0),
            "hold_sec": cfg.outbox.get("hold_sec", 24 * 3600)}


def make_schedule(cfg: ExpConfig) -> list[Send]:
    """送信の時刻と流れ。乱数の種・流れ・件数・間隔だけで決まり、方式によらない（全ノードで同じ）。"""
    rng = random.Random("schedule-{}".format(cfg.schedule_seed))
    t = 0.0
    out = []
    for seq in range(cfg.messages):
        t += rng.expovariate(1.0 / cfg.mean_interval)
        src, dest = cfg.flows[rng.randrange(len(cfg.flows))]
        out.append(Send(t, src, dest, seq))
    return out


def exp_body(cfg: ExpConfig, send: Send) -> bytes:
    """実験 ID 入りの本文（詰め物は 0。本文の中身は送信時間に影響しない）。"""
    return exp_payload(cfg.run_no, send.src, send.seq, bytes(cfg.payload_len))


def msg_chunks(app_id: int, dest: int, payload: bytes) -> list[bytes]:
    """スマホが TX に書き込むのと同じ BLE v2 の MSG フレーム（MeshGateway.on_ble_write へ渡す）。"""
    frame = B.Frame(B.KIND_MSG, msg_id=app_id, dest=dest, payload=payload)
    return B.chunk(frame.encode(), stream=APP_STREAM)


def data_airtime(payload_len: int, sf: int = 7, bw_hz: int = 125_000) -> float:
    """ユニキャスト 1 回分の電波の送信時間（経路なし・断片なしの DATA）。"""
    pkt = HEADER_SIZE + DATA_OVERHEAD + payload_len
    return lora_airtime(pkt + _E220_OVERHEAD, sf, bw_hz)


def estimate_origin_airtime(cfg: ExpConfig, addr: int, sf: int = 7, bw_hz: int = 125_000) -> float:
    """addr が自分で出すメッセージだけの、1 時間あたりの送信時間（秒）。中継・再送・ACK を含まない下限。"""
    sched = make_schedule(cfg)
    own = [s for s in sched if s.src == addr]
    if not own:
        return 0.0
    span = max(sched[-1].offset, cfg.mean_interval)
    return len(own) / span * 3600 * data_airtime(cfg.payload_len, sf, bw_hz)
