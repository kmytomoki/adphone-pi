# -*- coding: utf-8 -*-
"""sim/metrics.py  ―  シミュレーション結果の集計

メッセージの識別:
    - メッシュの鍵 MessageKey(src, msg_id)。中継されても変わらない
    - 実験 ID（本文の先頭に埋め込む。exp_payload / parse_exp_id）。蓄積転送の送り直しのように
      同じメッセージが別の msg_id で送られても、同じメッセージとして数えるため。
      別の msg_id で送ったときは alias() でもとのメッセージに結びつける
指標の定義は docs/research/experiment_plan.md §6。
"""
from __future__ import annotations

import struct
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from mesh.core import Delivery, MessageKey, TxMeta

BROADCAST_ADDR = 0xFFFF

# 締切つき到達率の締切（秒）の既定値
DEFAULT_TAUS = (30.0, 120.0, 600.0, 3600.0)

# 実験 ID: b"EX" + 試行番号(2B) + 送信元(2B) + 連番(4B) = 10 バイト
EXP_MAGIC = b"EX"
_EXP = struct.Struct("!2sHHI")
EXP_ID_LEN = _EXP.size


def exp_payload(run_no: int, src: int, seq: int, body: bytes) -> bytes:
    """body の先頭 EXP_ID_LEN バイトを実験 ID で置き換える（長さは変えない）。"""
    if len(body) < EXP_ID_LEN:
        raise ValueError("本文が短すぎて実験 ID を埋め込めません（{} バイト以上）".format(EXP_ID_LEN))
    return _EXP.pack(EXP_MAGIC, run_no & 0xFFFF, src & 0xFFFF, seq & 0xFFFFFFFF) + body[EXP_ID_LEN:]


def parse_exp_id(payload: bytes) -> tuple[int, int, int] | None:
    """本文から (試行番号, 送信元, 連番) を取り出す。実験 ID がなければ None。"""
    if len(payload) < EXP_ID_LEN or payload[:2] != EXP_MAGIC:
        return None
    _, run_no, src, seq = _EXP.unpack_from(payload)
    return run_no, src, seq


@dataclass
class MessageRecord:
    src: int
    dest: int
    sent_at: float
    expected: frozenset[int]          # 届くべきノード（送信時点で生きている相手）
    hop_distance: int | None          # 宛先までの最短ホップ数（ユニキャストのみ）
    receivers: dict[int, float] = field(default_factory=dict)   # ノード → 受信時刻
    tx_count: int = 0                 # このメッセージのために送られたパケット数（中継・ACK 含む）
    airtime: float = 0.0              # そのパケットの電波の占有時間の合計（秒）
    repeat: bool = False              # 同じ 2 台の間の 2 回目以降のやり取り
    after_failure: bool = False       # ノードの停止後に送ったもの
    exp_id: tuple[int, int, int] | None = None                 # 実験 ID（試行番号, 送信元, 連番）
    delivery_counts: Counter = field(default_factory=Counter)   # ノード → アプリ層へ渡した回数
    tx_kinds: Counter = field(default_factory=Counter)          # TxMeta.kind → 送信数

    @property
    def is_broadcast(self) -> bool:
        return self.dest == BROADCAST_ADDR

    def latency(self) -> float | None:
        """宛先（ユニキャスト）に最初に届くまでの時間。届いていなければ None。"""
        t = self.receivers.get(self.dest)
        return None if t is None else t - self.sent_at

    def as_dict(self) -> dict:
        return {
            "src": self.src, "dest": self.dest, "sent_at": self.sent_at,
            "exp_id": list(self.exp_id) if self.exp_id else None,
            "broadcast": self.is_broadcast, "hop_distance": self.hop_distance,
            "expected": sorted(self.expected),
            "receivers": {str(k): v for k, v in sorted(self.receivers.items())},
            "delivery_counts": {str(k): v for k, v in sorted(self.delivery_counts.items())},
            "latency": self.latency(), "tx_count": self.tx_count, "airtime": self.airtime,
            "tx_kinds": dict(self.tx_kinds), "repeat": self.repeat, "after_failure": self.after_failure,
        }


class Metrics:
    def __init__(self):
        self.messages: dict[MessageKey, MessageRecord] = {}
        self.tx_by_kind: Counter[str] = Counter()
        self.rx_results: Counter[str] = Counter()
        self.airtime_by_node: defaultdict[int, float] = defaultdict(float)
        self.lbt_deferrals = 0
        self.node_events: list[tuple[str, int, float]] = []   # (stop / restart, ノード, 時刻)
        self.fault_start: float | None = None                 # 最初の障害の時刻（前後の区切り）
        self._by_exp: dict[tuple[int, int, int], MessageKey] = {}
        self._alias: dict[MessageKey, MessageKey] = {}

    def on_origin(self, key: MessageKey, record: MessageRecord) -> None:
        self.messages[key] = record
        if record.exp_id is not None:
            self._by_exp[record.exp_id] = key

    def alias(self, key: MessageKey, exp_id: tuple[int, int, int]) -> None:
        """別の msg_id で送り直したメッセージ key を、実験 ID exp_id のメッセージに結びつける。"""
        primary = self._by_exp.get(exp_id)
        if primary is not None and key != primary:
            self._alias[key] = primary

    def _lookup(self, key: MessageKey | None) -> MessageRecord | None:
        if key is None:
            return None
        rec = self.messages.get(key)
        if rec is None and key in self._alias:
            rec = self.messages.get(self._alias[key])
        return rec

    def on_tx(self, sender: int, meta: TxMeta, airtime: float) -> None:
        self.tx_by_kind[meta.kind] += 1
        self.airtime_by_node[sender] += airtime
        rec = self._lookup(meta.key)
        if rec is not None:
            rec.tx_count += 1
            rec.airtime += airtime
            rec.tx_kinds[meta.kind] += 1

    def on_rx_result(self, reason: str) -> None:
        self.rx_results[reason] += 1

    def on_deliver(self, node: int, delivery: Delivery, now: float) -> None:
        rec = None
        exp = parse_exp_id(delivery.payload)
        if exp is not None and exp[1] == delivery.src:
            key = self._by_exp.get(exp)
            rec = self.messages.get(key) if key is not None else None
        if rec is None:
            rec = self._lookup(MessageKey(delivery.src, delivery.msg_id))
        if rec is not None:
            rec.receivers.setdefault(node, now)
            rec.delivery_counts[node] += 1

    def on_node_event(self, kind: str, node: int, now: float) -> None:
        self.node_events.append((kind, node, now))

    def records(self) -> list[dict]:
        """メッセージ単位の一覧（送った順）。試行単位の再標本化などの分析に使う。"""
        return [r.as_dict() for r in sorted(self.messages.values(), key=lambda r: r.sent_at)]

    def summary(self, duration: float, ttl: int | None = None,
                taus: tuple[float, ...] = DEFAULT_TAUS) -> dict:
        uni = [r for r in self.messages.values() if not r.is_broadcast]
        bc = [r for r in self.messages.values() if r.is_broadcast]
        delivered = [r for r in uni if r.dest in r.receivers]
        latencies = sorted(r.receivers[r.dest] - r.sent_at for r in delivered)
        reach = [len(r.expected & r.receivers.keys()) / len(r.expected) for r in bc if r.expected]
        beyond_ttl = [r for r in uni if ttl is not None and r.hop_distance is not None
                      and r.hop_distance > ttl]
        unreachable = [r for r in uni if r.hop_distance is None]
        within = [r for r in uni if r not in beyond_ttl and r not in unreachable]

        def mean(xs):
            return sum(xs) / len(xs) if xs else None

        def pct(xs, q):
            if not xs:
                return None
            return xs[min(len(xs) - 1, int(q * len(xs)))]

        def ratio(rs):
            return sum(1 for r in rs if r.dest in r.receivers) / len(rs) if rs else None

        repeat = [r for r in uni if r.repeat]
        repeat_hops = [r for r in repeat if r.hop_distance]
        after = [r for r in uni if r.after_failure]

        result = {
            "unicast_count": len(uni),
            # 同じ 2 台の間の 2 回目以降（経路を学んだ後）
            "unicast_repeat_count": len(repeat),
            "unicast_delivery_repeat":
                sum(1 for r in repeat if r.dest in r.receivers) / len(repeat) if repeat else None,
            "tx_per_unicast_repeat": mean([r.tx_count for r in repeat]),
            # 送信数 ÷ 最短ホップ数。データ + ACK を最短経路で 1 回ずつなら 2.0
            "tx_over_hops_repeat": mean([r.tx_count / r.hop_distance for r in repeat_hops]),
            "unicast_delivery_after_failure":
                sum(1 for r in after if r.dest in r.receivers) / len(after) if after else None,
            "unicast_delivery": len(delivered) / len(uni) if uni else None,
            # TTL の圏内にある宛先だけで見た到達率（アルゴリズム自体の性能）
            "unicast_delivery_within_ttl":
                sum(1 for r in within if r.dest in r.receivers) / len(within) if within else None,
            "unicast_beyond_ttl": len(beyond_ttl) / len(uni) if uni else None,
            "unicast_unreachable": len(unreachable) / len(uni) if uni else None,
            "broadcast_count": len(bc),
            "broadcast_reach": mean(reach),
            "tx_per_unicast": mean([r.tx_count for r in uni]),
            "tx_per_broadcast": mean([r.tx_count for r in bc]),
            "airtime_per_unicast": mean([r.airtime for r in uni]),
            "airtime_per_broadcast": mean([r.airtime for r in bc]),
            "latency_p50": pct(latencies, 0.5),
            "latency_p95": pct(latencies, 0.95),
            "tx_by_kind": dict(self.tx_by_kind),
            "rx_results": dict(self.rx_results),
            "collision_rate": (self.rx_results["collision"] / sum(self.rx_results.values())
                               if self.rx_results else None),
            "max_airtime_per_hour": (max(self.airtime_by_node.values()) / duration * 3600
                                     if self.airtime_by_node and duration > 0 else 0.0),
            "lbt_deferrals": self.lbt_deferrals,
        }

        # ── 研究用の指標（docs/research/experiment_plan.md §6） ──
        n_del = len(delivered)
        fs = self.fault_start
        result.update({
            # 送ってから τ 秒以内に宛先へ届いた割合（キーは τ の秒数の文字列）
            "unicast_delivery_by_tau": {
                "{:g}".format(tau): (sum(1 for r in uni if (r.latency() is not None and r.latency() <= tau))
                                     / len(uni) if uni else None)
                for tau in taus},
            # 宛先が同じメッセージを 2 回以上アプリ層へ渡した分の割合（届いたメッセージあたり）
            "dup_app_rate": (sum(max(0, r.delivery_counts[r.dest] - 1) for r in delivered) / n_del
                             if n_del else None),
            # 届いた 1 件あたりのコスト（届かなかったメッセージの送信も分子に入れる）
            "tx_per_delivered": sum(r.tx_count for r in uni) / n_del if n_del else None,
            "airtime_per_delivered": sum(r.airtime for r in uni) / n_del if n_del else None,
            # 1 ユニキャストあたりの種類別の送信数（origin / relay / retry / ack / hop_ack / nack）
            "tx_kinds_per_unicast": ({k: sum(r.tx_kinds[k] for r in uni) / len(uni)
                                      for k in sorted({k for r in uni for k in r.tx_kinds})}
                                     if uni else {}),
            # 最初の障害（faults）より前・後に送ったメッセージの到達率
            "fault_start": fs,
            "unicast_delivery_pre_fault": ratio([r for r in uni if fs is not None and r.sent_at < fs]),
            "unicast_delivery_post_fault": ratio([r for r in uni if fs is not None and r.sent_at >= fs]),
            "node_stops": sum(1 for e in self.node_events if e[0] == "stop"),
            "node_restarts": sum(1 for e in self.node_events if e[0] == "restart"),
        })
        return result
