# -*- coding: utf-8 -*-
"""
sim/scenarios.py  ―  トポロジとメッセージの流し方（シナリオ）

    line5    : 5 台を直線に並べる（隣としか届かない）。多段中継と TTL の限界を見る
    grid9    : 3×3 の格子
    random20 : 20 台をランダムに配置（平均で 4〜5 台と直接届く密度）
    churn20  : random20 の途中で 3 台が停止する（経路の切り替わりを見る）
    pairs20 / pairs20f : 決まった 2 台の間の繰り返し（経路学習）/ その途中で中継の要が停止

研究用の小さなトポロジ（docs/research/experiment_plan.md §1.3。送信元 1 → 宛先の固定の流れ）:
    line3    : T1 直線 S–R–D（代替経路なし）
    diamond4 : T2 ダイヤモンド S–{R1, R2}–D（ノードを共有しない 2 経路）
    ladder6  : T3 はしご S–{R1, R2}–{R3, R4}–D（横のリンクあり、3 ホップ）
    これらはトポロジのマスク（links）で「誰と誰が届くか」を固定する。

ノード間隔は RadioParams の公称到達距離から決めるので、SF や送信出力を
変えてもトポロジの「形」（誰と誰が直接届くか）はおおむね保たれる。

障害（リンクの途絶・ノードの停止と再起動）は sim/faults.py で指定し、Scenario.faults か
run_scenario(faults=...) で渡す。
"""
from __future__ import annotations

import inspect
import math
import os
import random
from dataclasses import dataclass, field
from typing import Callable

from mesh import ROUTERS
from mesh.core import NodeContext
from mesh.explog import ExpLog
from mesh.identity import AnnounceInfo, Identity
from mesh.nodedb import NodeDB

from .engine import Simulator
from .faults import Fault, compile_faults, resolve_stop_nodes
from .gateway_harness import MODES as GW_MODES
from .gateway_harness import GatewayHarness
from .metrics import BROADCAST_ADDR, DEFAULT_TAUS, EXP_ID_LEN, MessageRecord, exp_payload
from .radio import Medium, RadioParams

Positions = dict[int, tuple[float, float]]
Links = list[tuple[int, int]]


# ── トポロジ ─────────────────────────────────────────────
def line(n: int, spacing: float) -> Positions:
    return {i + 1: (i * spacing, 0.0) for i in range(n)}


def grid(rows: int, cols: int, spacing: float) -> Positions:
    return {r * cols + c + 1: (c * spacing, r * spacing) for r in range(rows) for c in range(cols)}


def diamond(spacing: float) -> Positions:
    """S=1, R1=2, R2=3, D=4。S–R・R–D の距離が spacing になる菱形。"""
    dx = spacing / math.hypot(1.0, 0.6)
    return {1: (0.0, 0.0), 2: (dx, 0.6 * dx), 3: (dx, -0.6 * dx), 4: (2 * dx, 0.0)}


def ladder(spacing: float) -> Positions:
    """S=1, R1=2, R2=3, R3=4, R4=5, D=6。上下の段の間隔と横の間隔がどちらも spacing 程度。"""
    h = spacing / 2
    dx = math.sqrt(spacing ** 2 - h ** 2)
    return {1: (0.0, 0.0), 2: (dx, h), 3: (dx, -h), 4: (2 * dx, h), 5: (2 * dx, -h), 6: (3 * dx, 0.0)}


LINE3_LINKS: Links = [(1, 2), (2, 3)]
DIAMOND4_LINKS: Links = [(1, 2), (1, 3), (2, 4), (3, 4)]
LADDER6_LINKS: Links = [(1, 2), (1, 3), (2, 3), (2, 4), (3, 5), (4, 5), (4, 6), (5, 6)]


def random_connected(n: int, range_m: float, mean_degree: float, params: RadioParams,
                     rng: random.Random, tries: int = 200) -> Positions:
    """平均次数が mean_degree 程度になる正方形にランダム配置する。全体がつながるまで引き直す。"""
    side = math.sqrt(n * math.pi * range_m ** 2 / (mean_degree + 1))
    for _ in range(tries):
        pos = {i + 1: (rng.uniform(0, side), rng.uniform(0, side)) for i in range(n)}
        medium = Medium(pos, params, random.Random(rng.getrandbits(32)))
        if _connected(medium):
            return pos
    raise RuntimeError("つながった配置を作れませんでした（mean_degree を上げてください）")


def _connected(medium: Medium) -> bool:
    addrs = list(medium.positions)
    seen = {addrs[0]}
    stack = [addrs[0]]
    while stack:
        a = stack.pop()
        for b in medium.neighbors(a):
            if b not in seen:
                seen.add(b)
                stack.append(b)
    return len(seen) == len(addrs)


# ── シナリオ ─────────────────────────────────────────────
@dataclass
class Scenario:
    name: str
    description: str
    build: Callable[[RadioParams, random.Random], Positions]
    messages: int = 60
    mean_interval: float = 10.0       # メッセージ間隔の平均（秒, 指数分布）
    unicast_ratio: float = 0.7
    payload_len: int = 30             # 平文の長さ（日本語約 10 文字）
    warmup: float = 90.0              # 起動時の ANNOUNCE（最大 60 秒に分散）が落ち着くまで待つ
    drain: float = 60.0               # 最後のメッセージの後に待つ時間
    failures: int = 0                 # 途中で停止させるノード数
    fail_central: bool = False        # True: 直接届く相手が多い（中継に使われやすい）ノードを止める
    pairs: int = 0                    # >0: ユニキャストをこの数の決まった 2 台の間でやり取りする
    fixed_shadowing: bool = True      # False ならシャドウイングなし（line5 で形を崩さない）
    flows: list[tuple[int, int]] = field(default_factory=list)   # 決まった（送信元, 宛先）の流れ
    links: Links | None = None        # トポロジのマスク（このリンクだけが届く）。None なら距離で決まる
    cut_mode: str = "blackout"        # マスク・途絶で切ったリンクの扱い（sim/radio.py Medium）
    faults: list[Fault] = field(default_factory=list)            # sim/faults.py の障害
    prekeyed: bool = False            # True: 全ノードが互いの鍵を知った状態で始める（鍵交換済み）


def _line_spacing(p: RadioParams) -> float:
    """隣とは平均 RSSI が感度 +4dB で届き、2 つ先とは感度 -5dB 程度で届かない間隔。"""
    return p.nominal_range_m(margin_db=4.0)


def _small_spacing(p: RadioParams) -> float:
    """研究用の小さなトポロジのリンク間隔（平均 RSSI が感度 +6dB）。届くかどうかはマスクで決める。"""
    return p.nominal_range_m(margin_db=6.0)


SCENARIOS: dict[str, Scenario] = {s.name: s for s in [
    Scenario("line5", "5 台を直線に配置（隣のノードとだけ届く）",
             lambda p, rng: line(5, _line_spacing(p)), fixed_shadowing=False),
    Scenario("grid9", "3×3 の格子（縦横の隣と届く。斜めはシャドウイング次第）",
             lambda p, rng: grid(3, 3, _line_spacing(p))),
    Scenario("random20", "20 台をランダム配置（平均 4〜5 台と直接届く）",
             lambda p, rng: random_connected(20, p.nominal_range_m(), 4.5, p, rng)),
    Scenario("churn20", "random20 で、途中に 3 台が停止する",
             lambda p, rng: random_connected(20, p.nominal_range_m(), 4.5, p, rng), failures=3),
    Scenario("pairs20", "random20 で、8 組の決まった 2 台が繰り返しやり取りする（経路学習の効果）",
             lambda p, rng: random_connected(20, p.nominal_range_m(), 4.5, p, rng),
             pairs=8, unicast_ratio=0.85, messages=80),
    Scenario("pairs20f", "pairs20 で、途中に中継の要になりやすい 3 台が停止する（経路の切り替え）",
             lambda p, rng: random_connected(20, p.nominal_range_m(), 4.5, p, rng),
             pairs=8, unicast_ratio=0.85, messages=80, failures=3, fail_central=True),
    Scenario("line3", "T1: 直線 S(1)–R(2)–D(3)。代替経路なし",
             lambda p, rng: line(3, _small_spacing(p)), fixed_shadowing=False,
             links=LINE3_LINKS, flows=[(1, 3)], unicast_ratio=1.0, messages=20,
             mean_interval=30.0, warmup=120.0, drain=120.0, prekeyed=True),
    Scenario("diamond4", "T2: ダイヤモンド S(1)–{R1(2), R2(3)}–D(4)",
             lambda p, rng: diamond(_small_spacing(p)), fixed_shadowing=False,
             links=DIAMOND4_LINKS, flows=[(1, 4)], unicast_ratio=1.0, messages=20,
             mean_interval=30.0, warmup=120.0, drain=120.0, prekeyed=True),
    Scenario("ladder6", "T3: はしご S(1)–{R1(2), R2(3)}–{R3(4), R4(5)}–D(6)",
             lambda p, rng: ladder(_small_spacing(p)), fixed_shadowing=False,
             links=LADDER6_LINKS, flows=[(1, 6)], unicast_ratio=1.0, messages=20,
             mean_interval=30.0, warmup=120.0, drain=120.0, prekeyed=True),
]}

# 既定（python3 -m sim）で回すシナリオ
DEFAULT_SCENARIOS = ["line5", "grid9", "random20", "churn20"]


STORE_FORWARD = ("off",) + GW_MODES


def run_scenario(scenario: Scenario, router: str = "flood_v1", seed: int = 1,
                 router_params: dict | None = None, radio: RadioParams | None = None,
                 routers: int = 0, faults: list[Fault] | None = None, run_no: int = 0,
                 taus: tuple[float, ...] = DEFAULT_TAUS, cut_mode: str | None = None,
                 with_records: bool = False, store_forward: str = "off",
                 retry_base: float = 300.0, retry_max: float = 3600.0,
                 hold_sec: float = 24 * 3600, drain: float | None = None,
                 prekeyed: bool | None = None, event_log_dir: str | None = None,
                 condition: str | None = None, messages: int | None = None,
                 mean_interval: float | None = None, relays=None) -> dict:
    """シナリオを 1 回実行して集計結果を返す。

    routers       : 直接届く相手が多い順に、この台数を ROUTER 役にする（役割を持つルーティングのみ）
    faults        : シナリオの faults に足す障害（sim/faults.py）
    run_no        : 実験 ID に入れる試行番号
    taus          : 締切つき到達率の締切（秒）
    cut_mode      : シナリオの cut_mode を上書きする
    with_records  : True なら結果の "messages" にメッセージ単位の一覧を入れる
    store_forward : "off"（Router に直接送る）/ "noretry"（送信箱を通すが送り直さない）/
                    "on"（送信箱で送り直す）。sim/gateway_harness.py
    retry_base / retry_max / hold_sec : 送信箱の送り直しの間隔の初期値・上限と保持期間（"on" のとき）
    drain         : 最後のメッセージの後に待つ秒数（シナリオの drain を上書き）。蓄積転送の評価では
                    途絶の長さ + 送り直しの間隔より長くする
    prekeyed      : True なら全ノードが互いの鍵を知った状態で始める（実機の「鍵交換済み」と同じ条件）。
                    None ならシナリオの prekeyed。鍵を持つルーター（managed_v2 / routed_v2）のみ
    event_log_dir : 指定すると、実機と同じ形式のイベントログ（mesh/explog.py）を
                    <event_log_dir>/<scenario>-<router>-s<seed>/<ノード>.jsonl に書く
    condition     : 条件の名前（例 "E1-T2-M2-stop"）。結果とログのヘッダに書き、分析（analysis/）で
                    試行をまとめるのに使う
    messages / mean_interval : シナリオの件数・送信間隔の平均を上書きする（シナリオ自体は書き換えない）
    relays        : 中継を許すノード（docs/research/experiment_plan.md の M1 / M1+）。指定したノードを
                    ROUTER、ほかを CLIENT_MUTE にする（役割を持つルーティングのみ）。
                    [2, 4]   : そのノード
                    "k_min"  : 直接届く相手が多い順に k 台を ROUTER にしたとき、すべての 2 台のあいだに
                               （ROUTER だけを中継に使い、届くホップ数の範囲で）道ができる最小の k
                    "k_plus" : 中継の要（faults の "central" と同じ選び方）を除いても道が残る最小の k
                    どちらも配置だけから決まり、乱数の並びは変わらない
    """
    if store_forward not in STORE_FORWARD:
        raise ValueError("store_forward は {} のいずれか（現在 {}）".format(
            "/".join(STORE_FORWARD), store_forward))
    params = radio or RadioParams()
    if not scenario.fixed_shadowing:
        params = RadioParams(**{**params.__dict__, "shadowing_sigma_db": 0.0})
    rng = random.Random(seed)
    positions = scenario.build(params, rng)
    router_cls = ROUTERS[router]
    rparams = dict(router_params or {})
    mask = {frozenset(l) for l in scenario.links} if scenario.links is not None else None
    cmode = cut_mode or scenario.cut_mode

    sim_seed = rng.getrandbits(32)
    if routers and _accepts(router_cls, "roles"):
        medium = Simulator.preview_medium(positions, params, sim_seed, mask, cmode)
        by_degree = sorted(positions, key=lambda a: -len(medium.neighbors(a)))
        rparams["roles"] = {a: "ROUTER" for a in by_degree[:routers]}
    relay_set = None
    if relays is not None:
        if not _accepts(router_cls, "roles"):
            raise ValueError("{} は役割を持たないので relays は使えません".format(router))
        if isinstance(relays, str):
            medium = Simulator.preview_medium(positions, params, sim_seed, mask, cmode)
            relay_set = choose_relays(medium, relays, router_cls.reach_hops(rparams))
        else:
            relay_set = sorted(int(a) for a in relays)
        rparams["role"] = "CLIENT_MUTE"
        rparams["roles"] = {a: "ROUTER" for a in relay_set}
    n_messages = scenario.messages if messages is None else messages
    interval = scenario.mean_interval if mean_interval is None else mean_interval

    # Router のイベント（send_failed など）は集計に入れ、送信箱があればそこへも渡す。
    # Router は Simulator の中で作られるので、sim と harness はあとから holder に入れる
    holder: dict = {}
    wants_events = _accepts(router_cls, "on_event")

    def kw_for(ctx: NodeContext) -> dict:
        if not wants_events:
            return dict(rparams)
        addr = ctx.address

        def on_event(event: str, info: dict) -> None:
            holder["sim"].metrics.on_router_event(addr, event, info, holder["sim"].now)
            explog = holder["sim"].nodes[addr].explog
            if explog is not None:
                explog.router_event(event, info)
            if "harness" in holder:
                holder["harness"].forward_event(addr, event, info)
        return {**rparams, "on_event": on_event}

    keyed = scenario.prekeyed if prekeyed is None else prekeyed
    if keyed and not (_accepts(router_cls, "identity") and _accepts(router_cls, "nodedb")):
        if prekeyed:
            raise ValueError("{} は鍵を持たないので prekeyed は使えません".format(router))
        keyed = False       # シナリオの既定で有効でも、鍵を持たないルーター（flood_v1）では無視する

    def factory(ctx: NodeContext):
        kw = kw_for(ctx)
        if keyed:
            # 鍵はルーターが自分で作るときと同じ引き方（ノードの乱数から 64 バイト）で作る。
            # 鍵の値も、その後の乱数の並びも、prekeyed でないときと同じになる
            rnd = ctx.random()
            kw["identity"] = Identity.from_seed(bytes(rnd.getrandbits(8) for _ in range(64)))
            kw["nodedb"] = NodeDB()
        return router_cls(ctx, **kw)

    sim = Simulator(positions, factory, params, seed=sim_seed, mask=mask, cut_mode=cmode)
    holder["sim"] = sim
    if keyed:
        _share_keys(sim)
    run_id = None
    if event_log_dir:
        run_id = "{}-{}-s{}".format(scenario.name, router, seed)
        _attach_explogs(sim, event_log_dir, run_id, params, scenario=scenario.name, router=router,
                        seed=seed, run_no=run_no, store_forward=store_forward, prekeyed=keyed,
                        cut_mode=cmode, condition=condition,
                        faults=[_fault_desc(f) for f in list(scenario.faults) + list(faults or [])])
    harness = None
    if store_forward != "off":
        harness = holder["harness"] = GatewayHarness(sim, store_forward, retry_base=retry_base,
                                                     retry_max=retry_max, hold_sec=hold_sec)
        harness.attach_all()
    addrs = sorted(positions)
    diameter = _diameter(sim)

    # 停止させるノード（送受信の端点には選ばない）
    if scenario.failures and scenario.fail_central:
        doomed = _central_nodes(sim, scenario.failures)
    else:
        doomed = rng.sample(addrs, scenario.failures) if scenario.failures else []

    # 障害で止めるノードも送受信の端点にしない。障害は rng を使わないので、
    # 障害の有無で配置・送信の時刻・宛先の選び方は変わらない
    all_faults = list(scenario.faults) + list(faults or [])
    central = lambda n, excluded: _next_central(sim, excluded)  # noqa: E731
    stopped = sorted(set(resolve_stop_nodes(all_faults, addrs, central)))
    endpoints = [a for a in addrs if a not in doomed and a not in stopped]
    pairs = _choose_pairs(sim, endpoints, scenario.pairs, rng) if scenario.pairs else []
    talked: set[frozenset[int]] = set()

    t = scenario.warmup
    send_times = []
    for _ in range(n_messages):
        t += rng.expovariate(1.0 / interval)
        send_times.append(t)
    end = send_times[-1] + (scenario.drain if drain is None else drain) if send_times else scenario.warmup

    if all_faults:
        schedule = compile_faults(all_faults, addrs, sim.medium.neighbors, central,
                                  base=scenario.warmup, horizon=end, seed=seed)
        sim.apply_faults(schedule, _restart_factory(router_cls, kw_for))
        sim.metrics.fault_start = schedule.first_start

    fail_at = scenario.warmup + (end - scenario.warmup) / 3
    if run_id:
        # 分析（analysis/load.py）が障害の前後を分けるための時刻（実機の topology に当たる）
        for node in sim.nodes.values():
            node.explog.note("faults", base=scenario.warmup, end=end,
                             fault_start=sim.metrics.fault_start, stopped=stopped,
                             legacy_fail_at=fail_at if doomed else None, legacy_doomed=sorted(doomed))
    for a in doomed:
        sim.schedule(fail_at, sim.nodes[a].kill)

    reach = router_cls.reach_hops(rparams)
    for seq, at in enumerate(send_times):
        if rng.random() < scenario.unicast_ratio:
            if scenario.flows:
                src, dest = rng.choice(scenario.flows)
            elif pairs:
                src, dest = rng.choice(pairs)
                if rng.random() < 0.5:
                    src, dest = dest, src
            else:
                src = rng.choice(endpoints)
                dest = rng.choice([a for a in endpoints if a != src])
            repeat = frozenset((src, dest)) in talked
            talked.add(frozenset((src, dest)))
        else:
            src, dest, repeat = rng.choice(endpoints), BROADCAST_ADDR, False
        payload = bytes(rng.getrandbits(8) for _ in range(scenario.payload_len))
        exp_id = None
        if len(payload) >= EXP_ID_LEN:
            exp_id = (run_no & 0xFFFF, src, seq)
            payload = exp_payload(run_no, src, seq, payload)
        after = bool(doomed) and at >= fail_at
        sim.schedule(at, lambda src=src, dest=dest, payload=payload, repeat=repeat, after=after,
                     exp_id=exp_id: _send(sim, src, dest, payload, repeat, after, exp_id, harness))

    sim.run(end)
    outbox_info = harness.finalize() if harness is not None else {}
    for node in sim.nodes.values():
        if node.explog is not None:
            node.explog.close()
    result = sim.metrics.summary(duration=end, ttl=reach, taus=taus)
    result.update(outbox_info)
    result.update({
        "scenario": scenario.name, "router": router, "seed": seed,
        "nodes": len(addrs), "diameter": diameter, "duration": end,
        "router_params": {k: (v.hex() if isinstance(v, bytes) else v) for k, v in rparams.items()
                          if k != "roles"},
        "routers": sorted(rparams.get("roles", {})),
        "relays": relay_set,
        "message_count": n_messages,      # "messages" は with_records のメッセージ単位の一覧
        "mean_interval": interval,
        "router_stats": _router_stats(sim),
        "run_no": run_no,
        "cut_mode": cmode,
        "stopped_nodes": stopped,
        "faults": [_fault_desc(f) for f in all_faults],
        "prekeyed": keyed,
        "condition": condition,
        "event_log": os.path.join(event_log_dir, run_id) if run_id else None,
        "store_forward": store_forward,
        "outbox": ({"retry_base": retry_base, "retry_max": retry_max, "hold_sec": hold_sec}
                   if store_forward == "on" else None),
    })
    if with_records:
        result["messages"] = sim.metrics.records()
    return result


def _send(sim: Simulator, src: int, dest: int, payload: bytes,
          repeat: bool = False, after_failure: bool = False,
          exp_id: tuple[int, int, int] | None = None, harness: GatewayHarness | None = None) -> None:
    node = sim.nodes[src]
    if not node.alive:
        return
    dist = sim.hop_distances(src)
    if dest == BROADCAST_ADDR:
        expected = frozenset(a for a in dist if a != src)
        hop = None
    else:
        expected = frozenset([dest])
        hop = dist.get(dest)
    record = MessageRecord(src, dest, sim.now, expected, hop,
                           repeat=repeat, after_failure=after_failure, exp_id=exp_id)
    if harness is not None:
        harness.submit(src, dest, payload, record)      # 送信箱が Router に送り、集計に登録する
        return
    key = node.router.send(dest, payload)
    sim.metrics.on_origin(key, record)
    if node.explog is not None:
        node.explog.submit(exp_id, dest, key)           # 実機の実験用ノードと同じ submit を残す


def _attach_explogs(sim: Simulator, base_dir: str, run_id: str, params: RadioParams, **header) -> None:
    """各ノードに実機と同じ形式のログ（mesh/explog.py）を付ける。時刻はすべて仮想時刻。"""
    for addr, node in sim.nodes.items():
        node.explog = ExpLog(os.path.join(base_dir, run_id, "{}.jsonl".format(addr)), addr, run_id,
                             wall=lambda: sim.now, mono=lambda: sim.now, airtime=params.airtime,
                             sf=params.sf, bw_hz=params.bw_hz, program="sim", **header)
        node.explog.attach(node)
    # 再起動したノードは、新しい Router の情報を書いて stats の定期記録をやり直す
    sim.restart_hooks.append(lambda node: node.explog.attach(node))


def _reach_all(medium: Medium, nodes: list[int], relays: set[int], max_hops: int) -> bool:
    """nodes のどの 2 台のあいだにも、途中が relays だけで max_hops 以内の道があるか。"""
    alive = set(nodes)
    for a in nodes:
        dist = {a: 0}
        frontier = [a]
        while frontier:
            nxt = []
            for x in frontier:
                if x != a and x not in relays:
                    continue            # 中継しないノードからは先へ進めない
                if dist[x] >= max_hops:
                    continue
                for y in medium.neighbors(x):
                    if y in alive and y not in dist:
                        dist[y] = dist[x] + 1
                        nxt.append(y)
            frontier = nxt
        if len(dist) < len(alive):
            return False
    return True


def _central_of(medium: Medium, nodes: list[int]) -> int | None:
    """_central_nodes(sim, 1) と同じ選び方（直接届く相手が多い順に、止めても残りがつながるノード）。"""
    for a in sorted(nodes, key=lambda a: -len(medium.neighbors(a))):
        rest = [b for b in nodes if b != a]
        seen, stack = {rest[0]}, [rest[0]]
        while stack:
            x = stack.pop()
            for y in medium.neighbors(x):
                if y in rest and y not in seen:
                    seen.add(y)
                    stack.append(y)
        if len(seen) == len(rest):
            return a
    return None


def choose_relays(medium: Medium, policy: str, max_hops: int) -> list[int]:
    """relays="k_min" / "k_plus" の中継集合（run_scenario の説明を参照）。"""
    nodes = sorted(medium.positions)
    by_degree = sorted(nodes, key=lambda a: -len(medium.neighbors(a)))
    if policy == "k_min":
        alive, removed = nodes, None
    elif policy == "k_plus":
        removed = _central_of(medium, nodes)
        alive = [a for a in nodes if a != removed]
    else:
        raise ValueError("relays は ノードのリスト / 'k_min' / 'k_plus'（現在 {!r}）".format(policy))
    for k in range(1, len(nodes) + 1):
        chosen = by_degree[:k]
        if _reach_all(medium, alive, set(chosen) - {removed}, max_hops):
            return sorted(chosen)
    return sorted(nodes)


def _share_keys(sim: Simulator) -> None:
    """全ノードの NodeDB に、他の全ノードの鍵・役割・名前を ANNOUNCE を受けたのと同じ形で入れる。"""
    routers = {a: n.router for a, n in sim.nodes.items()}
    for a, r in routers.items():
        for b, other in routers.items():
            if a != b:
                info = AnnounceInfo(other.identity.ed_pub, other.identity.dh_pub, other.role,
                                    other.node_name)
                r.nodedb.learn(b, info, sim.now)


def _accepts(router_cls: type, name: str) -> bool:
    """router_cls のコンストラクタが引数 name を受け取るか（**kw で親クラスに渡すものも含む）。"""
    for cls in router_cls.__mro__:
        init = cls.__dict__.get("__init__")
        if init is not None and name in inspect.signature(init).parameters:
            return True
    return False


def _restart_factory(router_cls: type, kw_for: Callable[[NodeContext], dict]):
    """再起動したノードの Router を作る。鍵と NodeDB は（実機ではファイルなので）引き継ぐ。"""
    inherits = _accepts(router_cls, "identity") and _accepts(router_cls, "nodedb")

    def make(ctx: NodeContext, old):
        kw = kw_for(ctx)
        if inherits and old is not None:
            kw["identity"] = old.identity
            kw["nodedb"] = old.nodedb
        return router_cls(ctx, **kw)

    return make


def _fault_desc(f: Fault) -> dict:
    d = {"type": type(f).__name__}
    d.update({k: (list(map(list, v)) if isinstance(v, list) else v) for k, v in vars(f).items()})
    return d


def _central_nodes(sim: Simulator, n: int) -> list[int]:
    """直接届く相手が多い順に、止めても残りがつながったままになるノードを n 台選ぶ。"""
    chosen: list[int] = []
    for a in sorted(sim.nodes, key=lambda a: -len(sim.medium.neighbors(a))):
        if len(chosen) == n:
            break
        rest = [b for b in sim.nodes if b not in chosen and b != a]
        if _connected_subset(sim, rest):
            chosen.append(a)
    return chosen


def _next_central(sim: Simulator, excluded: list[int]) -> int | None:
    """excluded 以外で、_central_nodes と同じ基準の次のノード（sim/faults.py の "central"）。"""
    for a in sorted(sim.nodes, key=lambda a: -len(sim.medium.neighbors(a))):
        if a in excluded:
            continue
        rest = [b for b in sim.nodes if b not in excluded and b != a]
        if _connected_subset(sim, rest):
            return a
    return None


def _connected_subset(sim: Simulator, nodes: list[int]) -> bool:
    members = set(nodes)
    seen = {nodes[0]}
    stack = [nodes[0]]
    while stack:
        a = stack.pop()
        for b in sim.medium.neighbors(a):
            if b in members and b not in seen:
                seen.add(b)
                stack.append(b)
    return seen == members


def _choose_pairs(sim: Simulator, endpoints: list[int], n: int,
                  rng: random.Random) -> list[tuple[int, int]]:
    """2 ホップ以上離れた 2 台の組を優先して n 組選ぶ（経路学習の効果が見えるように）。"""
    far, near = [], []
    for i, a in enumerate(endpoints):
        dist = sim.hop_distances(a)
        for b in endpoints[i + 1:]:
            (far if dist.get(b, 0) >= 2 else near).append((a, b))
    rng.shuffle(far)
    rng.shuffle(near)
    return (far + near)[:n]


def _diameter(sim: Simulator) -> int | None:
    worst = 0
    for a in sim.nodes:
        dist = sim.hop_distances(a)
        if len(dist) < len(sim.nodes):
            return None
        worst = max(worst, max(dist.values()))
    return worst


def _router_stats(sim: Simulator) -> dict:
    """ルーターが stats を持っていれば全ノード分を合計する（再起動前の Router の分も含む）。"""
    total: dict[str, int] = {}
    for router in [n.router for n in sim.nodes.values()] + sim.retired_routers:
        st = getattr(router, "stats", None)
        if st is None:
            continue
        for k, v in vars(st).items():
            if isinstance(v, int):
                total[k] = total.get(k, 0) + v
    return total
