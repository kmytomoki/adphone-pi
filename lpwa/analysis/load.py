# -*- coding: utf-8 -*-
"""
analysis/load.py  ―  実験ログを読み、試行（Run）とメッセージ（Message）の表にする

入力（どれも mesh/explog.py の形式か、それに対応するもの）:
    - 実機の実験用ノード（tools/exp_node.py）のログ: <run_id>/<addr>.jsonl
    - シミュレータの --event-log: <シナリオ>-<ルーター>-s<seed>/<addr>.jsonl（同じ形式。時刻は仮想時刻）
    - シミュレータの --messages-out: 1 行 1 メッセージの JSONL（大量のシミュレーション向けの速い経路）

メッセージは実験 ID（本文の先頭 10 バイト）で数える。送信元の "submit" が実験 ID とメッシュの ID の
対応を持ち（送信箱の送り直しは resend: true）、中継・ACK などの "tx" はメッシュの ID（key_msg_id）で
そのメッセージに結びつく。結びつかない送信（ANNOUNCE など）は制御の負荷として別に数える。
区間の再送は「同じノードが同じパケット（送信元・ID・断片・試行回数）を 2 回以上送った」回数で数える。
"""
from __future__ import annotations

import glob
import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field

BROADCAST = 0xFFFF


@dataclass
class Message:
    exp_id: tuple[int, int, int]
    src: int
    dest: int
    t_submit: float
    t_submit_mono: float | None = None
    deliveries: dict[int, list[float]] = field(default_factory=dict)   # ノード → アプリ層へ渡した時刻
    keys: set[int] = field(default_factory=set)                      # メッシュの msg_id（送り直し分も）
    resends: int = 0
    sent: bool = True                 # False: Router が例外を出して送れなかった
    tx: Counter = field(default_factory=Counter)                     # 種類 → 送信数
    airtime: float = 0.0
    hop_retries: int = 0
    rtt: float | None = None          # 送信元の submit → delivered（単調時計。M3・M4）
    expected: frozenset[int] | None = None                           # ブロードキャストで届くべきノード

    @property
    def broadcast(self) -> bool:
        return self.dest == BROADCAST

    @property
    def tx_count(self) -> int:
        return sum(self.tx.values())

    def first_delivery(self, node: int | None = None) -> float | None:
        times = self.deliveries.get(self.dest if node is None else node)
        return min(times) if times else None

    @property
    def latency(self) -> float | None:
        t = self.first_delivery()
        return None if t is None else t - self.t_submit

    @property
    def delivered(self) -> bool:
        return bool(self.deliveries.get(self.dest))


@dataclass
class Run:
    run_id: str
    condition: str
    source: str                       # "exp_node" / "sim" / "sim_messages" / それ以外のプログラム名
    header: dict = field(default_factory=dict)
    nodes: list[int] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    skipped: dict[int, list[int]] = field(default_factory=dict)
    ready: dict[int, dict] = field(default_factory=dict)
    fault_start: float | None = None
    base: float | None = None
    t_first: float | None = None
    t_last: float | None = None
    duration: float | None = None     # 送信時間の集計に使う長さ（シミュレーションは 0 からの仮想時刻）
    node_airtime: dict[int, float] = field(default_factory=dict)
    max_airtime_per_hour: float | None = None   # --messages-out のときだけ（集計済みの値）
    dropped: dict[int, Counter] = field(default_factory=dict)
    tx_by_kind: Counter = field(default_factory=Counter)
    control_tx: Counter = field(default_factory=Counter)             # メッセージに結びつかない送信
    control_airtime: float = 0.0
    warnings: list[str] = field(default_factory=list)
    path: str = ""

    @property
    def unicast(self) -> list[Message]:
        return [m for m in self.messages if not m.broadcast]

    @property
    def broadcasts(self) -> list[Message]:
        return [m for m in self.messages if m.broadcast]


# ════════════════════════════════════════════════════════════
#  イベントログ（実機・シミュレータの --event-log）
# ════════════════════════════════════════════════════════════
def _read_jsonl(path: str) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"event": "_broken", "line": n})   # 電源断で途中まで書かれた行など
    return out


def seq_gaps(lines: list[dict]) -> list[str]:
    """header ごとに seq が 0 から欠けずに続いているか。"""
    gaps, expect = [], None
    for ln in lines:
        if ln.get("event") == "_broken":
            gaps.append("壊れた行（{} 行目）".format(ln["line"]))
            continue
        if ln.get("event") == "header":
            expect = 0
        if expect is not None and ln.get("seq") != expect:
            gaps.append("seq が {} のはずが {}".format(expect, ln.get("seq")))
            expect = ln.get("seq")
        if expect is not None:
            expect += 1
    return gaps


def _condition_of(header: dict) -> str:
    if header.get("condition"):
        return header["condition"]
    if header.get("program") == "sim":
        return "{}/{}/{}".format(header.get("scenario"), header.get("router"), header.get("store_forward"))
    return str(header.get("method") or header.get("program") or "unknown")


def is_run_dir(path: str) -> bool:
    return os.path.isdir(path) and bool(glob.glob(os.path.join(path, "*.jsonl")))


def load_run(run_dir: str) -> Run:
    """1 試行分のフォルダ（ノードごとの JSONL）を読む。"""
    files = sorted(glob.glob(os.path.join(run_dir, "*.jsonl")))
    if not files:
        raise FileNotFoundError("ログが見つかりません: {}".format(run_dir))
    per_file = [(p, _read_jsonl(p)) for p in files]
    header = next((ln for _, lines in per_file for ln in lines if ln.get("event") == "header"), {})
    run = Run(run_id=header.get("run_id") or os.path.basename(os.path.normpath(run_dir)),
              condition=_condition_of(header), source=header.get("program") or "unknown",
              header=header, path=run_dir)

    msgs: dict[tuple, Message] = {}
    key_to_exp: dict[tuple[int, int], tuple] = {}       # (送信元, msg_id) → 実験 ID
    pending_tx: list[tuple[int, dict]] = []
    events: list[tuple[int, dict]] = []
    times: list[float] = []
    leaks: Counter = Counter()
    for path, lines in per_file:
        node = next((ln.get("node") for ln in lines if "node" in ln), None)
        if node is not None:
            run.nodes.append(node)
        for g in seq_gaps(lines):
            run.warnings.append("ノード {}: {}".format(node, g))
        allowed = None
        for ln in lines:
            ev = ln.get("event")
            if "t_wall" in ln:
                times.append(ln["t_wall"])
            if ev == "header":
                links = ((ln.get("exp_config") or {}).get("topology") or {}).get("links")
                allowed = None if links is None else {frozenset(l) for l in links}
            elif ev == "submit" and ln.get("exp_id"):
                exp = tuple(ln["exp_id"])
                m = msgs.get(exp)
                if m is None and not ln.get("resend"):
                    m = msgs[exp] = Message(exp, ln["node"], ln["dest"], ln["t_wall"], ln.get("t_mono"),
                                            sent=ln.get("key_msg_id") is not None)
                if m is None:
                    continue
                if ln.get("resend"):
                    m.resends += 1
                if ln.get("key_msg_id") is not None:
                    m.keys.add(ln["key_msg_id"])
                    m.sent = True
                    key_to_exp[(ln["key_src"], ln["key_msg_id"])] = exp
            elif ev == "tx":
                pending_tx.append((node, ln))
            elif ev in ("deliver", "router_event"):
                events.append((node, ln))
            elif ev == "rx" and ln.get("dropped"):
                run.dropped.setdefault(node, Counter())[ln.get("cut")] += 1
            elif ev == "rx" and allowed is not None and ln.get("last_hop") not in (None, node) \
                    and frozenset((ln["last_hop"], node)) not in allowed:
                leaks[node] += 1            # 遮断したはずのリンクから捨てられずに通った
            elif ev == "skipped":
                run.skipped[ln["node"]] = ln["seqs"]
            elif ev == "ready":
                run.ready[ln["node"]] = {"complete": ln["complete"], "missing": ln["missing"]}
                if not ln["complete"]:
                    run.warnings.append("ノード {}: 送信開始の時点で ANNOUNCE が届いていない相手 {}".format(
                        ln["node"], ln["missing"]))
            elif ev == "faults":            # シミュレータ
                run.fault_start = ln.get("fault_start")
                run.base = ln.get("base")
                run.duration = ln.get("end")
            elif ev == "topology":          # 実機の論理的な遮断
                run.base = ln.get("base", run.base)
                starts = [s[0] for spans in (ln.get("outages") or {}).values() for s in spans]
                if starts:
                    run.fault_start = min(starts + ([run.fault_start] if run.fault_start else []))
            elif ev == "schedule" and run.base is None:
                run.base = ln.get("base")
            elif ev == "fault":             # 実験の自動化（P1-2）が書く
                t = ln.get("t_wall")
                if t is not None and (run.fault_start is None or t < run.fault_start):
                    run.fault_start = t
    for node, n in sorted(leaks.items()):
        run.warnings.append("ノード {}: topology.links にないリンクから {} 件のパケットが捨てられずに通った".format(node, n))
    run.nodes = sorted(set(run.nodes))
    run.t_first, run.t_last = (min(times), max(times)) if times else (None, None)
    if run.duration is None and times:
        run.duration = run.t_last - run.t_first

    # 送信をメッセージに結びつける（区間の再送 = 同じノードが同じパケットを 2 回以上送った分）
    seen_pkt: Counter = Counter()
    for node, ln in pending_tx:
        kind = ln.get("kind")
        air = ln.get("airtime_est") or 0.0
        run.tx_by_kind[kind] += 1
        run.node_airtime[node] = run.node_airtime.get(node, 0.0) + air
        exp = key_to_exp.get((ln.get("key_src"), ln.get("key_msg_id")))
        m = msgs.get(exp) if exp else None
        pkt = (node, ln.get("src"), ln.get("msg_id"), ln.get("frag"), ln.get("attempt"))
        repeat = ln.get("decoded", True) and seen_pkt[pkt] > 0
        seen_pkt[pkt] += 1
        if m is None:
            run.control_tx[kind] += 1
            run.control_airtime += air
            continue
        m.tx[kind] += 1
        m.airtime += air
        if repeat:
            m.hop_retries += 1

    # 配送と往復時間
    for node, ln in events:
        if ln["event"] == "deliver":
            exp = tuple(ln["exp_id"]) if ln.get("exp_id") else key_to_exp.get((ln.get("src"), ln.get("msg_id")))
            m = msgs.get(exp) if exp else None
            if m is not None and (m.broadcast or node == m.dest):
                m.deliveries.setdefault(node, []).append(ln["t_wall"])
        elif ln.get("name") == "delivered":
            exp = key_to_exp.get((node, (ln.get("info") or {}).get("msg_id")))
            m = msgs.get(exp) if exp else None
            if m is not None and m.rtt is None and m.t_submit_mono is not None and "t_mono" in ln:
                m.rtt = ln["t_mono"] - m.t_submit_mono
    others = set(run.nodes)
    for m in msgs.values():
        if m.broadcast:
            m.expected = frozenset(others - {m.src})
    run.messages = sorted(msgs.values(), key=lambda m: m.t_submit)
    return run


# ════════════════════════════════════════════════════════════
#  シミュレータの --messages-out
# ════════════════════════════════════════════════════════════
def load_messages_jsonl(path: str) -> list[Run]:
    """--messages-out の JSONL（1 行 1 メッセージ）を、試行ごとの Run にする。"""
    runs: dict[tuple, Run] = {}
    for ln in _read_jsonl(path):
        if ln.get("event") == "_broken":
            continue
        rid = ln.get("run_id") or "{}-{}-s{}".format(ln.get("scenario"), ln.get("router"), ln.get("seed"))
        cond = ln.get("condition") or "{}/{}/{}".format(ln.get("scenario"), ln.get("router"),
                                                      ln.get("store_forward"))
        run = runs.get((cond, rid))
        if run is None:
            run = runs[(cond, rid)] = Run(run_id=rid, condition=cond, source="sim_messages",
                                          header={k: ln.get(k) for k in ("scenario", "router", "seed",
                                                                         "store_forward", "condition")},
                                          fault_start=ln.get("fault_start"), duration=ln.get("duration"),
                                          max_airtime_per_hour=ln.get("max_airtime_per_hour"), path=path)
        exp = tuple(ln["exp_id"]) if ln.get("exp_id") else (0, ln["src"], len(run.messages))
        m = Message(exp, ln["src"], ln["dest"], ln["sent_at"], resends=ln.get("resends", 0),
                    tx=Counter(ln.get("tx_kinds") or {}), airtime=ln.get("airtime", 0.0),
                    expected=frozenset(ln.get("expected") or []) if ln.get("broadcast") else None)
        counts = ln.get("delivery_counts") or {}
        for node, t in (ln.get("receivers") or {}).items():
            m.deliveries[int(node)] = [t] * max(1, counts.get(node, 1))
        run.messages.append(m)
    for run in runs.values():
        run.messages.sort(key=lambda m: m.t_submit)
        run.nodes = sorted({m.src for m in run.messages} | {n for m in run.messages for n in m.deliveries})
    return list(runs.values())


def _is_messages_jsonl(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as f:
            first = json.loads(f.readline() or "{}")
    except (OSError, json.JSONDecodeError):
        return False
    return "sent_at" in first and "event" not in first


def find_runs(paths: list[str]) -> list[Run]:
    """フォルダ・ファイルを混ぜて渡せる。フォルダは、ノードの JSONL を直接含むもの（1 試行）か、
    その親（複数の試行）。ファイルは --messages-out の JSONL。"""
    runs: list[Run] = []
    for p in paths:
        if os.path.isfile(p):
            if not _is_messages_jsonl(p):
                raise ValueError("--messages-out の JSONL ではありません: {}".format(p))
            runs.extend(load_messages_jsonl(p))
        elif is_run_dir(p):
            runs.append(load_run(p))
        elif os.path.isdir(p):
            subs = sorted(d for d in glob.glob(os.path.join(p, "**"), recursive=True) if is_run_dir(d))
            if not subs:
                raise FileNotFoundError("試行のログが見つかりません: {}".format(p))
            runs.extend(load_run(d) for d in subs)
        else:
            raise FileNotFoundError(p)
    return runs


def by_condition(runs: list[Run]) -> dict[str, list[Run]]:
    out: dict[str, list[Run]] = defaultdict(list)
    for r in runs:
        out[r.condition].append(r)
    return dict(sorted(out.items()))
