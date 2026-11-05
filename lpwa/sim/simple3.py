#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sim/simple3.py  ―  3 台の単純なシミュレーション（送信 A・B → 受信 C）

    cd Raspberry/lpwa && python3 -m sim.simple3 [--out results/simple3] [--jobs 4]

条件は experiments/simple3/conditions.json。計算は既存のシミュレータ（sim/viz/session.py の
LiveSession）で、ここでは送信の時刻を決め、受信の数と時間を数えて図にする。

    順番に送る     : M0。A, B, A, B … と、前の 1 個が C に届いてから次を送る
    ランダムに送る : M0。A・B がそれぞれ時間幅 W の中の一様乱数の時刻に送る
    今回の方式     : M4。ランダムと同じ時刻に送る（違いは方式だけ）

受信パケット数  : C のアプリ層に届いたメッセージの数（重複と再送は数えない）
全パケットの到達時間 : 最初の送信から、C に最後に届いたパケットまでの秒数
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import multiprocessing as mp
import os
import random
from collections import defaultdict

from analysis.stats import cluster_bootstrap, mean_of

from .radio import RadioParams
from .viz.session import LiveSession

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONDITIONS = os.path.join(os.path.dirname(HERE), "experiments", "simple3", "conditions.json")
PATTERNS = ("sequential", "random", "proposed")


def load_conditions(path: str = DEFAULT_CONDITIONS) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def radio_params(cond: dict, radio: dict | None = None) -> RadioParams:
    return RadioParams(**(cond["radio"] if radio is None else radio))


def slot_sec(cond: dict) -> float:
    """前の 1 個が C に届いてから次を送る間隔（電波 + 送信側と受信側の UART + 余裕）。"""
    p = radio_params(cond)
    n = cond["packet_len_bytes"]
    return p.airtime(n) + 2 * p.uart_time(n) + cond["guard_sec"]


def sequential_schedule(cond: dict) -> list[tuple[float, int]]:
    a, b = cond["nodes"]["A"], cond["nodes"]["B"]
    slot = slot_sec(cond)
    total = 2 * cond["packets_per_sender"]
    return [(i * slot, a if i % 2 == 0 else b) for i in range(total)]


def random_schedule(cond: dict, window: float, seed: int) -> list[tuple[float, int]]:
    """方式によらず同じ時刻になるよう、シミュレータとは別の乱数で作る。"""
    rng = random.Random("simple3-{}-{}".format(window, seed))
    times = [(rng.uniform(0, window), src) for src in (cond["nodes"]["A"], cond["nodes"]["B"])
             for _ in range(cond["packets_per_sender"])]
    return sorted(times)


def _session_config(cond: dict, method: str, seed: int, radio: dict | None) -> dict:
    n, side = cond["nodes"], cond["side_m"]
    return {
        "preset": "line3", "method": method, "seed": seed, "links": None, "flows": [], "prekeyed": True,
        "announce_sec": 0, "retry_base": cond["retry_base_sec"], "retry_max": cond["retry_max_sec"],
        "radio": dict(cond["radio"] if radio is None else radio),
        "positions": {str(n["A"]): [0.0, 0.0], str(n["B"]): [side, 0.0],
                      str(n["C"]): [side / 2, side * math.sqrt(3) / 2]},
    }


def _max_air_per_hour(trace_events: list[dict]) -> float:
    """ノードごとの、どの 1 時間をとっても最大の送信時間（秒）。"""
    by_node: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for e in trace_events:
        if e["k"] == "tx":
            by_node[e["node"]].append((e["t"], e["air"]))
    worst = 0.0
    for items in by_node.values():
        start, total = 0, 0.0
        for t, air in items:
            total += air
            while items[start][0] <= t - 3600.0:
                total -= items[start][1]
                start += 1
            worst = max(worst, total)
    return worst


def run_trial(cond: dict, pattern: str, window: float | None, seed: int, radio: dict | None = None) -> dict:
    """1 試行を実行して結果を返す。"""
    method = cond["patterns"][pattern]["method"]
    schedule = sequential_schedule(cond) if pattern == "sequential" else random_schedule(cond, window, seed)
    session = LiveSession(_session_config(cond, method, seed, radio))
    dest = cond["nodes"]["C"]
    for at, src in schedule:
        session.sim.schedule(at, lambda src=src: session.send(src, dest))
    last_send = schedule[-1][0]
    total = len(schedule)

    def received() -> list[float]:
        return [m.receivers[dest] for m in session.sim.metrics.messages.values() if dest in m.receivers]

    session.advance(last_send + cond["drain_sec"])
    if pattern == "proposed":
        # 全部届くか、送信箱の保持期限までの間、少しずつ進める
        while len(received()) < total and session.now < last_send + cond["cap_sec"]:
            session.advance(session.now + 60.0)

    arrivals = sorted(received())
    records = session.sim.metrics.records()
    first_send = min(r["sent_at"] for r in records)
    m = session.sim.metrics
    return {
        "pattern": pattern, "window": window, "seed": seed, "sent": len(records), "received": len(arrivals),
        "completion": arrivals[-1] - first_send if arrivals else None,
        "arrivals": [a - first_send for a in arrivals],
        "send_times": [r["sent_at"] for r in records],
        "all_arrived": len(arrivals) == total,
        "collisions": m.rx_results["collision"], "rx_results": dict(m.rx_results),
        "tx": sum(m.tx_by_kind.values()), "tx_by_kind": dict(m.tx_by_kind),
        "airtime": sum(m.airtime_by_node.values()), "max_air_per_hour": _max_air_per_hour(session.trace.events),
        "duplicates": sum(max(0, r["delivery_counts"].get(str(dest), 0) - 1) for r in records),
        "resends": sum(r["resends"] for r in records), "end": session.now,
    }


def _job(args):
    return run_trial(*args)


def run_all(cond: dict, radio: dict | None = None, jobs: int = 1, seeds: int | None = None) -> list[dict]:
    seeds = cond["seeds"] if seeds is None else seeds
    # 順番に送るときは、ばらつきなしなら 1 回で決まる。ばらつきありの参考条件では乱数の分だけ回す
    seq_seeds = 1 if radio is None else seeds
    tasks = [(cond, "sequential", None, s, radio) for s in range(1, seq_seeds + 1)]
    for w in cond["windows_sec"]:
        for pattern in ("random", "proposed"):
            tasks += [(cond, pattern, w, s, radio) for s in range(1, seeds + 1)]
    if jobs > 1:
        with mp.get_context("spawn").Pool(jobs) as pool:
            return pool.map(_job, tasks, chunksize=1)
    return [_job(t) for t in tasks]


# ── 検算（シミュレータを使わない計算） ───────────────────────────
def theory_random(cond: dict, window: float) -> float:
    """ランダムに送ったときの受信数の近似。相手の 100 個のどれとも重ならない確率から求める。"""
    tau = radio_params(cond).airtime(cond["packet_len_bytes"])
    n = cond["packets_per_sender"]
    return 2 * n * (1 - 2 * tau / window) ** n


def survivors_by_timing(cond: dict, schedule: list[tuple[float, int]]) -> int:
    """送信待ち（1 台は同時に 1 個）を入れて電波の時間を求め、重ならなかった個数を数える。

    ばらつきなしの M0 では、シミュレータの結果と一致するはず。
    """
    p = radio_params(cond)
    n = cond["packet_len_bytes"]
    uart, tau = p.uart_time(n), p.airtime(n)
    free: dict[int, float] = defaultdict(float)
    spans = []
    for at, src in schedule:
        start = max(at, free[src]) + uart
        free[src] = start + tau
        spans.append((start, start + tau, src))
    return sum(1 for s, e, src in spans
               if not any(s2 < e and e2 > s and src2 != src for s2, e2, src2 in spans))


# ── 集計 ────────────────────────────────────────────────────
def summarize(cond: dict, trials: list[dict]) -> list[dict]:
    rows = []
    seq = [t for t in trials if t["pattern"] == "sequential"]
    for w in cond["windows_sec"]:
        for pattern in PATTERNS:
            items = seq if pattern == "sequential" else [t for t in trials if t["pattern"] == pattern and t["window"] == w]
            row = {"window": w, "pattern": pattern, "label": cond["patterns"][pattern]["label"], "trials": len(items),
                   "all_arrived_trials": sum(t["all_arrived"] for t in items),
                   "theory_received": theory_random(cond, w) if pattern == "random" else ""}
            for key in ("received", "completion", "collisions", "tx", "airtime", "max_air_per_hour", "duplicates", "resends"):
                est = cluster_bootstrap(items, mean_of(key), n=cond["resamples"] if len(items) > 1 else 1)
                row[key] = est.value
                row[key + "_lo"], row[key + "_hi"] = est.lo, est.hi
            rows.append(row)
    return rows


def write_outputs(cond: dict, trials: list[dict], rows: list[dict], out: str, note: str = "") -> list[str]:
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "trials.jsonl"), "w", encoding="utf-8") as f:
        for t in trials:
            f.write(json.dumps({k: v for k, v in t.items() if k != "send_times"}, ensure_ascii=False) + "\n")
    with open(os.path.join(out, "summary.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return figures(cond, trials, rows, out, note)


def figures(cond: dict, trials: list[dict], rows: list[dict], out: str, note: str = "") -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from analysis.figures import SERIES, TEXT_2, _setup
    from matplotlib.ticker import FuncFormatter

    _setup()
    color = {"sequential": SERIES[0], "random": SERIES[1], "proposed": SERIES[2]}
    style = {"sequential": "-", "random": "--", "proposed": "-."}
    windows = cond["windows_sec"]
    total = 2 * cond["packets_per_sender"]
    made = []
    xs = [r["completion_hi"] for r in rows] + [r["completion_lo"] for r in rows]
    xmin, xmax = min(xs) / 1.6, max(xs) * 2.2

    # 主の図: 到達時間の位置に、受信数の高さの棒を立てる
    fig, axes = plt.subplots(1, len(windows), figsize=(4.3 * len(windows), 4.3), sharex=True, sharey=True)
    for ax, w in zip(axes, windows):
        here = [r for r in rows if r["window"] == w]
        placed: list[float] = []
        for r in here:
            x = r["completion"]
            # 到達時間がほぼ同じ棒は重なるので、見えるように少しずらす（値は文字で示す）
            drawn = x
            while any(abs(math.log10(drawn / p)) < 0.075 for p in placed):
                drawn *= 10 ** 0.09
            placed.append(drawn)
            ax.bar(drawn, r["received"], width=drawn * 0.14, color=color[r["pattern"]], label=r["label"], zorder=2)
            if r["trials"] > 1:
                ax.errorbar(drawn, r["received"],
                            yerr=[[r["received"] - r["received_lo"]], [r["received_hi"] - r["received"]]],
                            xerr=[[max(0, x - r["completion_lo"])], [max(0, r["completion_hi"] - x)]],
                            color=TEXT_2, linewidth=1, capsize=2.5, zorder=3)
        # 値は棒に重ねず、軸の下に並べる
        for i, r in enumerate(here):
            ax.text(0.0, -0.21 - i * 0.065, "{}: {:.1f} 個、{:,.0f} 秒".format(r["label"], r["received"], r["completion"]),
                    transform=ax.transAxes, fontsize=9, color="black", va="top")
        ax.axhline(total, color=TEXT_2, linewidth=0.8, linestyle=":", zorder=1)
        ax.set_xscale("log")
        ax.set_xlim(xmin, xmax)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: "{:,.0f}".format(v)))
        ax.set_ylim(0, total * 1.1)
        ax.set_title("W = {:,} 秒（1 台あたり平均 {:g} 秒に 1 個）".format(w, w / cond["packets_per_sender"]), fontsize=10)
        ax.set_xlabel("全パケットの到達時間 [秒]（対数目盛）")
        ax.grid(axis="x", visible=False)
    axes[0].set_ylabel("受信パケット数 [個]（全 {} 個）".format(total))
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 1.05))
    if note:
        fig.text(0.5, -0.24, note, ha="center", fontsize=8.5, color=TEXT_2)
    path = os.path.join(out, "simple3_main.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    made.append(path)

    # 補助の図: 受信数の時間推移（試行の平均）
    fig, axes = plt.subplots(1, len(windows), figsize=(4.3 * len(windows), 3.6), sharex=True, sharey=True)
    grid = [xmin * (xmax / xmin) ** (i / 300) for i in range(301)]
    for ax, w in zip(axes, windows):
        for pattern in PATTERNS:
            items = [t for t in trials if t["pattern"] == pattern and (pattern == "sequential" or t["window"] == w)]
            ys = [sum(sum(1 for a in t["arrivals"] if a <= g) for t in items) / len(items) for g in grid]
            ax.plot(grid, ys, color=color[pattern], linestyle=style[pattern], linewidth=2,
                    label=cond["patterns"][pattern]["label"])
        ax.axhline(total, color=TEXT_2, linewidth=0.8, linestyle=":")
        ax.set_xscale("log")
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: "{:,.0f}".format(v)))
        ax.set_ylim(0, total * 1.1)
        ax.set_title("W = {:,} 秒".format(w), fontsize=10)
        ax.set_xlabel("最初の送信からの時間 [秒]（対数目盛）")
    axes[0].set_ylabel("それまでに受信した数 [個]")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 1.08))
    path = os.path.join(out, "simple3_timeline.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    made.append(path)
    return made


def _print_table(rows: list[dict]) -> None:
    print("W\tパターン\t受信\t到達時間\t衝突\t送信回数\t占有時間\t最大秒/時\t重複\t全数到達\t理論値")
    for r in rows:
        print("{}\t{}\t{:.1f}\t{:,.1f}\t{:.1f}\t{:.0f}\t{:.1f}\t{:.1f}\t{:.1f}\t{}/{}\t{}".format(
            r["window"], r["label"], r["received"], r["completion"], r["collisions"], r["tx"], r["airtime"],
            r["max_air_per_hour"], r["duplicates"], r["all_arrived_trials"], r["trials"],
            "{:.1f}".format(r["theory_received"]) if r["theory_received"] != "" else ""))


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m sim.simple3", description="3 台の単純なシミュレーション")
    ap.add_argument("--conditions", default=DEFAULT_CONDITIONS)
    ap.add_argument("--out", default=os.path.join("results", "simple3"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--check", action="store_true", help="ばらつきありの参考条件（radio_check）で回す")
    ap.add_argument("--replot", action="store_true", help="実行せず、保存した trials.jsonl から集計と図を作り直す")
    args = ap.parse_args()
    cond = load_conditions(args.conditions)
    radio = cond["radio_check"] if args.check else None
    out = os.path.join(args.out, "radio_check") if args.check else args.out
    note = "校正前の無線モデルによるシミュレーション。棒は{}回の平均、誤差棒は 95% 信頼区間。棒が重なるときは少しずらして描き、値は文字で示す".format(cond["seeds"])
    if args.replot:
        with open(os.path.join(out, "trials.jsonl"), encoding="utf-8") as f:
            trials = [json.loads(line) for line in f]
        rows = summarize(cond, trials)
        paths = figures(cond, trials, rows, out, note)
    else:
        trials = run_all(cond, radio, args.jobs)
        rows = summarize(cond, trials)
        paths = write_outputs(cond, trials, rows, out, note)
    for path in paths:
        print(path)
    _print_table(rows)


if __name__ == "__main__":
    main()
