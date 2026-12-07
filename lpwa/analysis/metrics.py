# -*- coding: utf-8 -*-
"""
analysis/metrics.py  ―  試行ごとの指標（docs/research/experiment_plan.md §6）

名前がシミュレータの集計（sim/metrics.py Metrics.summary）と同じ指標は、同じ定義にしてある
（tests/test_analysis.py で一致を確かめる）。
"""
from __future__ import annotations

import statistics
from collections import Counter

from .load import Message, Run

DEFAULT_TAUS = (30.0, 120.0, 600.0, 3600.0)
DEFAULT_BUDGET_SEC = 360.0     # 送信予算（仮の値。setting.ini airtime_budget_sec と同じ）


def pct(xs: list[float], q: float) -> float | None:
    """sim/metrics.py と同じ分位点（並べた値の int(q·n) 番目）。"""
    if not xs:
        return None
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def _ratio(msgs: list[Message]) -> float | None:
    return sum(1 for m in msgs if m.delivered) / len(msgs) if msgs else None


def run_metrics(run: Run, taus: tuple[float, ...] = DEFAULT_TAUS,
                budget_sec: float = DEFAULT_BUDGET_SEC) -> dict:
    uni = run.unicast
    delivered = [m for m in uni if m.delivered]
    n_del = len(delivered)
    lat = sorted(m.latency for m in delivered)
    rtt = sorted(m.rtt for m in uni if m.rtt is not None)
    fs = run.fault_start
    tx_kinds = Counter()
    for m in uni:
        tx_kinds.update(m.tx)

    def mean(xs):
        return sum(xs) / len(xs) if xs else None

    reach = [len(m.expected & set(m.deliveries)) / len(m.expected)
             for m in run.broadcasts if m.expected]
    if run.max_airtime_per_hour is not None:
        max_air = run.max_airtime_per_hour
    elif run.node_airtime and run.duration:
        max_air = max(run.node_airtime.values()) / run.duration * 3600
    else:
        max_air = None

    return {
        "run_id": run.run_id,
        "condition": run.condition,
        "source": run.source,
        "nodes": len(run.nodes),
        # 件数（プールした比率・ブートストラップに使う）
        "unicast_count": len(uni),
        "unicast_delivered": n_del,
        "unicast_not_sent": sum(1 for m in uni if not m.sent),
        "skipped": sum(len(v) for v in run.skipped.values()),
        # 到達率
        "unicast_delivery": n_del / len(uni) if uni else None,
        "unicast_delivery_by_tau": {
            "{:g}".format(t): (sum(1 for m in uni if m.latency is not None and m.latency <= t) / len(uni)
                               if uni else None) for t in taus},
        "fault_start": fs,
        "unicast_delivery_pre_fault": _ratio([m for m in uni if fs is not None and m.t_submit < fs]),
        "unicast_delivery_post_fault": _ratio([m for m in uni if fs is not None and m.t_submit >= fs]),
        "broadcast_count": len(run.broadcasts),
        "broadcast_reach": mean(reach),
        # 遅延（届いたものだけ。到達率と組で見る）
        "latency_p50": pct(lat, 0.5),
        "latency_p95": pct(lat, 0.95),
        "latency_median": statistics.median(lat) if lat else None,
        "latency_max": lat[-1] if lat else None,
        "rtt_p50": pct(rtt, 0.5),
        "rtt_count": len(rtt),
        # 重複
        "dup_app_rate": (sum(len(m.deliveries[m.dest]) - 1 for m in delivered) / n_del if n_del else None),
        "duplicates": sum(len(m.deliveries[m.dest]) - 1 for m in delivered),
        # 通信負荷（届かなかったメッセージのコストも分子に入れる）
        "tx_per_unicast": mean([m.tx_count for m in uni]),
        "tx_per_delivered": sum(m.tx_count for m in uni) / n_del if n_del else None,
        "airtime_per_delivered": sum(m.airtime for m in uni) / n_del if n_del else None,
        "tx_kinds_per_unicast": {k: v / len(uni) for k, v in sorted(tx_kinds.items())} if uni else {},
        "relay_per_unicast": mean([m.tx["relay"] for m in uni]),
        "retry_per_unicast": mean([m.tx["retry"] for m in uni]),
        "hop_retry_per_unicast": mean([m.hop_retries for m in uni]),
        "resend_per_unicast": mean([m.resends for m in uni]),
        "control_tx": sum(run.control_tx.values()),
        "control_airtime": run.control_airtime,
        "max_airtime_per_hour": max_air,
        "budget_ratio": max_air / budget_sec if max_air is not None and budget_sec else None,
        # その他
        "dropped": {str(n): dict(c) for n, c in sorted(run.dropped.items())},
        "warnings": list(run.warnings),
        # 条件ごとにプールした比率・分布を出すための件数と値（report.py が使う。CSV には出さない）
        "_counts": {
            "by_tau": {"{:g}".format(t): sum(1 for m in uni if m.latency is not None and m.latency <= t)
                       for t in taus},
            "pre_fault": _counts([m for m in uni if fs is not None and m.t_submit < fs]),
            "post_fault": _counts([m for m in uni if fs is not None and m.t_submit >= fs]),
            "tx_total": sum(m.tx_count for m in uni),
            "airtime_total": sum(m.airtime for m in uni),
        },
        "_latencies": lat,
        "_post_fault_series": [(m.t_submit - fs, m.delivered) for m in uni] if fs is not None else [],
    }


def _counts(msgs: list[Message]) -> dict:
    return {"n": len(msgs), "delivered": sum(1 for m in msgs if m.delivered)}


def flow_table(run: Run) -> dict[str, dict]:
    """流れ（送信元→宛先）ごとの簡単な表（tools/exp_summary.py の表示用）。"""
    by: dict[tuple[int, int], list[Message]] = {}
    for m in run.unicast:
        by.setdefault((m.src, m.dest), []).append(m)
    out = {}
    for (src, dest), msgs in sorted(by.items()):
        lat = sorted(m.latency for m in msgs if m.delivered)
        got = sum(1 for m in msgs if m.delivered)
        out["{}->{}".format(src, dest)] = {
            "submitted": len(msgs),
            "delivered": got,
            "pdr": got / len(msgs),
            "duplicates": sum(len(m.deliveries[m.dest]) - 1 for m in msgs if m.delivered),
            "resends": sum(m.resends for m in msgs),
            "latency_p50": statistics.median(lat) if lat else None,
            "latency_max": lat[-1] if lat else None,
            "not_sent": sum(1 for m in msgs if not m.sent),
        }
    return out
