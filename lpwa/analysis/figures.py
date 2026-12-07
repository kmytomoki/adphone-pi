# -*- coding: utf-8 -*-
"""
analysis/figures.py  ―  図（docs/research/experiment_plan.md §7.4）。matplotlib が要る

卒業論文に貼る静止画（PNG）なので、明るい背景の 1 種類だけを作る。表（summary.csv / summary.md）を
必ず一緒に出すので、図は値を読ませるためでなく形を見せるためのもの。

色の決め方（dataviz の方法。配色は検証スクリプトで確認済み: 隣り合う色の色覚の違いでの差 ΔE ≥ 9.1）:
    - 条件の色は、条件の名前を並べた順に固定の 8 色を割り当てる（どの図でも同じ条件は同じ色）
    - 1 系列の棒グラフ・散布図は 1 色（slot 1）。区別は軸の名前と、点のそばに書いた条件の名前で
    - 線には色に加えて印の形も変える（白黒の印刷・色覚の違いでも区別できるように）
    - 文字は文字の色（濃い灰）。系列の色を文字に使わない
    - 軸は 1 本だけ（2 つの縦軸を重ねない）
"""
from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

# 参照パレット（dataviz references/palette.md の明るい面）
SURFACE = "#fcfcfb"
TEXT = "#0b0b0b"
TEXT_2 = "#52514e"
GRID = "#e4e3df"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
LINESTYLES = ["-", "--", "-.", (0, (1, 1.5)), (0, (5, 1.5, 1, 1.5, 1, 1.5)), (0, (8, 2)), (0, (3, 3)), (0, (1, 3))]
MAX_SERIES = len(SERIES)

_JP_FONTS = ["Yu Gothic", "Meiryo", "BIZ UDGothic", "Noto Sans CJK JP", "Noto Sans JP",
             "IPAexGothic", "IPAGothic", "MS Gothic"]


def _setup() -> bool:
    """日本語のフォントがあれば使う。なければ英語の見出しにする（True なら日本語）。"""
    names = {f.name for f in font_manager.fontManager.ttflist}
    jp = next((n for n in _JP_FONTS if n in names), None)
    plt.rcParams.update({
        "font.family": [jp, "DejaVu Sans"] if jp else ["DejaVu Sans"],
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "axes.edgecolor": GRID, "axes.labelcolor": TEXT_2, "xtick.color": TEXT_2, "ytick.color": TEXT_2,
        "text.color": TEXT, "axes.titlecolor": TEXT, "axes.titlesize": 12, "axes.labelsize": 10,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
        "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
        "lines.linewidth": 1.6, "lines.markersize": 5.5, "figure.dpi": 150, "savefig.dpi": 150,
    })
    return jp is not None


def _t(jp: bool, ja: str, en: str) -> str:
    return ja if jp else en


def _colors(conditions: list[str]) -> dict[str, tuple[str, str]]:
    """条件 → (色, 印)。名前の順に固定。9 個目からは色を割り当てない（図から外す）。"""
    return {c: (SERIES[i], MARKERS[i]) for i, c in enumerate(sorted(conditions)[:MAX_SERIES])}


def _save(fig, out_dir: str, name: str, made: list[str]) -> None:
    path = os.path.join(out_dir, name)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    made.append(path)


def pdr_bars(summary, out_dir, jp, made, key="pdr", name="pdr_by_condition.png", title=None):
    rows = [r for r in summary if r.get(key) is not None]
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(6.4, 0.45 * len(rows) + 1.2))
    ys = list(range(len(rows)))[::-1]
    vals = [r[key] * 100 for r in rows]
    lo = [max(0.0, (r[key] - r[key + "_lo"]) * 100) if r[key + "_lo"] is not None else 0 for r in rows]
    hi = [max(0.0, (r[key + "_hi"] - r[key]) * 100) if r[key + "_hi"] is not None else 0 for r in rows]
    ax.barh(ys, vals, height=0.55, color=SERIES[0], edgecolor=SURFACE, linewidth=2)
    ax.errorbar(vals, ys, xerr=[lo, hi], fmt="none", ecolor=TEXT_2, elinewidth=1, capsize=3)
    for y, v, h, r in zip(ys, vals, hi, rows):
        ax.text(min(v + h + 1.5, 101), y, "{:.1f}%  (n={})".format(v, r["runs"]), va="center",
                ha="left", fontsize=8.5, color=TEXT)
    ax.set_yticks(ys, [r["condition"] for r in rows])
    ax.set_xlim(0, 118)
    ax.set_xticks([0, 20, 40, 60, 80, 100])
    ax.grid(axis="y", visible=False)
    ax.set_xlabel(_t(jp, "到達率 [%]（95% 信頼区間, 試行単位）", "Delivery ratio [%] (95% CI, by run)"))
    ax.set_title(title or _t(jp, "条件ごとの最終到達率", "Final delivery ratio by condition"), loc="left")
    _save(fig, out_dir, name, made)


def pdr_tau(summary, out_dir, jp, made, taus):
    colors = _colors([r["condition"] for r in summary])
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    for r in summary:
        if r["condition"] not in colors:
            continue
        col, mk = colors[r["condition"]]
        ys = [r["pdr_tau_{:g}".format(t)] for t in taus]
        if any(y is None for y in ys):
            continue
        ax.plot(taus, [y * 100 for y in ys], color=col, marker=mk, label=r["condition"])
    ax.set_xscale("log")
    ax.set_xticks(list(taus), ["{:g}".format(t) for t in taus])
    ax.set_ylim(0, 105)
    ax.set_xlabel(_t(jp, "締切 τ [s]（対数）", "Deadline τ [s] (log)"))
    ax.set_ylabel(_t(jp, "τ 以内の到達率 [%]", "Delivered within τ [%]"))
    ax.set_title(_t(jp, "締切つき到達率", "Delivery ratio within deadline"), loc="left")
    _legend_below(ax, len(colors))
    _save(fig, out_dir, "pdr_tau.png", made)


def _legend_below(ax, n: int) -> None:
    """凡例は線に重ならないよう図の下に出す（線の横に名前を書くと値の近い線どうしで重なるため）。"""
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=min(3, max(1, n)), fontsize=8.5)


def latency_ecdf(groups, out_dir, jp, made):
    colors = _colors(list(groups))
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    drawn = False
    for cond, rows in sorted(groups.items()):
        if cond not in colors:
            continue
        lat = sorted(x for r in rows for x in r["_latencies"])
        if not lat:
            continue
        col, _ = colors[cond]
        ys = [(i + 1) / len(lat) * 100 for i in range(len(lat))]
        style = LINESTYLES[sorted(colors).index(cond) % len(LINESTYLES)]
        ax.step(lat, ys, where="post", color=col, linestyle=style, label="{} (n={})".format(cond, len(lat)))
        drawn = True
    if not drawn:
        plt.close(fig)
        return
    ax.set_xscale("log")
    ax.set_ylim(0, 102)
    ax.set_xlabel(_t(jp, "遅延 [s]（対数。届いたものだけ）", "Latency [s] (log, delivered only)"))
    ax.set_ylabel(_t(jp, "累積の割合 [%]", "Cumulative share [%]"))
    ax.axhline(50, color=TEXT_2, linewidth=0.8, linestyle=":")
    ax.set_title(_t(jp, "遅延の分布（ECDF。点線は 50% = 中央値）", "Latency ECDF (dotted = median)"), loc="left")
    _legend_below(ax, len(colors))
    _save(fig, out_dir, "latency_ecdf.png", made)


def tradeoff(summary, out_dir, jp, made):
    rows = [r for r in summary if r.get("pdr") is not None and r.get("airtime_per_delivered") is not None]
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    for r in rows:
        x, y = r["airtime_per_delivered"], r["pdr"] * 100
        xerr = [[x - (r["airtime_per_delivered_lo"] or x)], [(r["airtime_per_delivered_hi"] or x) - x]]
        yerr = [[y - (r["pdr_lo"] or r["pdr"]) * 100], [(r["pdr_hi"] or r["pdr"]) * 100 - y]]
        ax.errorbar([x], [y], xerr=xerr, yerr=yerr, fmt="o", color=SERIES[0], ecolor=TEXT_2,
                    elinewidth=1, capsize=3, markeredgecolor=SURFACE, markeredgewidth=1.5, markersize=7)
        ax.annotate(r["condition"], (x, y), xytext=(7, 5), textcoords="offset points", fontsize=8.5, color=TEXT)
    ax.set_xlim(left=0)
    ax.set_ylim(0, 105)
    ax.set_xlabel(_t(jp, "届いた 1 件あたりの電波占有時間 [s]", "Airtime per delivered message [s]"))
    ax.set_ylabel(_t(jp, "最終到達率 [%]", "Final delivery ratio [%]"))
    ax.set_title(_t(jp, "到達率と通信負荷のトレードオフ", "Delivery vs. airtime cost"), loc="left")
    _save(fig, out_dir, "tradeoff.png", made)


def post_fault_series(groups, out_dir, jp, made, window=30.0):
    colors = _colors(list(groups))
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    drawn = False
    for cond, rows in sorted(groups.items()):
        pts = [p for r in rows for p in r["_post_fault_series"]]
        if not pts or cond not in colors:
            continue
        bins: dict[int, list[bool]] = {}
        for t, ok in pts:
            bins.setdefault(int(t // window), []).append(ok)
        ks = sorted(bins)
        col, mk = colors[cond]
        ax.plot([(k + 0.5) * window for k in ks], [sum(bins[k]) / len(bins[k]) * 100 for k in ks],
                color=col, marker=mk, label=cond)
        drawn = True
    if not drawn:
        plt.close(fig)
        return
    ax.axvline(0, color=TEXT_2, linewidth=1, linestyle="--")
    ax.set_ylim(0, 115)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.annotate(_t(jp, "障害の開始", "fault start"), (0, 112), xytext=(4, 0), textcoords="offset points",
                fontsize=8.5, color=TEXT_2, va="top")
    ax.set_xlabel(_t(jp, "障害の開始からの送信時刻 [s]（{:g} 秒ごと）", "Send time from fault start [s] ({:g} s bins)")
                  .format(window))
    ax.set_ylabel(_t(jp, "到達率 [%]", "Delivery ratio [%]"))
    ax.set_title(_t(jp, "障害の前後の到達率", "Delivery around the fault"), loc="left")
    _legend_below(ax, len(colors))
    _save(fig, out_dir, "pdr_around_fault.png", made)


def node_airtime(summary, out_dir, jp, made, budget):
    rows = [r for r in summary if r.get("max_airtime_per_hour") is not None]
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(6.4, 0.45 * len(rows) + 1.2))
    ys = list(range(len(rows)))[::-1]
    vals = [r["max_airtime_per_hour"] for r in rows]
    ax.barh(ys, vals, height=0.55, color=SERIES[0], edgecolor=SURFACE, linewidth=2)
    for y, v in zip(ys, vals):
        ax.text(v + budget * 0.01, y, "{:.0f} s/h".format(v), va="center", ha="left", fontsize=8.5, color=TEXT)
    ax.axvline(budget, color=TEXT_2, linewidth=1, linestyle="--")
    ax.text(budget, 1.01, _t(jp, "送信予算 {:g} s/h（仮）", "budget {:g} s/h (tentative)").format(budget),
            transform=ax.get_xaxis_transform(), ha="center", va="bottom", fontsize=8.5, color=TEXT_2)
    ax.set_yticks(ys, [r["condition"] for r in rows])
    ax.set_xlim(0, max(max(vals), budget) * 1.25)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel(_t(jp, "ノードの最大送信時間 [s/h]（試行の平均）", "Max per-node airtime [s/h] (mean of runs)"))
    ax.set_title(_t(jp, "送信時間と送信予算", "Airtime vs. budget"), loc="left", pad=16)
    _save(fig, out_dir, "node_airtime.png", made)


def make_all(out_dir: str, summary: list[dict], groups: dict, taus, budget: float) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    jp = _setup()
    made: list[str] = []
    pdr_bars(summary, out_dir, jp, made)
    if any(r.get("pdr_post_fault") is not None for r in summary):
        pdr_bars(summary, out_dir, jp, made, key="pdr_post_fault", name="pdr_post_fault.png",
                 title=_t(jp, "障害の後に送ったものの到達率", "Delivery ratio after the fault"))
        post_fault_series(groups, out_dir, jp, made)
    pdr_tau(summary, out_dir, jp, made, taus)
    latency_ecdf(groups, out_dir, jp, made)
    tradeoff(summary, out_dir, jp, made)
    node_airtime(summary, out_dir, jp, made, budget)
    return made
