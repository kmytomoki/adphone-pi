# -*- coding: utf-8 -*-
"""
analysis/stats.py  ―  統計（docs/research/experiment_plan.md §7）

同じ試行の中のメッセージは独立ではない（同じ時間帯の電波・同じ経路表）ので、信頼区間は
**試行を単位**にした再標本化（クラスタ・ブートストラップ）で出す。標準ライブラリだけで書く。

    cluster_bootstrap(items, stat)          1 条件の統計量と 95% 信頼区間
    diff_bootstrap(a, b, stat)              2 条件の差（b − a）
    ratio_bootstrap(a, b, stat)             2 条件の比（b / a）
    equivalence(ci, margin)                 差の信頼区間が ±margin に収まるか（H1 の判定）
    permutation_p(a, b)                     試行ごとの値の平均の差の並べ替え検定（両側）
    holm(pvalues)                           Holm 法で補正した p 値
    wilson(k, n)                            比率の Wilson 信頼区間（試行内の相関を無視する参考値）
    sample_size(p1, p2, ...)                §7.3 の必要なメッセージ数・試行数
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from statistics import NormalDist
from typing import Callable, Sequence, TypeVar

T = TypeVar("T")

DEFAULT_RESAMPLES = 10_000


@dataclass(frozen=True)
class Estimate:
    value: float | None
    lo: float | None
    hi: float | None
    n: int                  # 試行の数

    def as_dict(self) -> dict:
        return {"value": self.value, "lo": self.lo, "hi": self.hi, "n": self.n}


def _quantile(sorted_xs: list[float], q: float) -> float:
    """線形補間の分位点（sorted_xs は並べ済み）。"""
    if len(sorted_xs) == 1:
        return sorted_xs[0]
    pos = q * (len(sorted_xs) - 1)
    i = int(math.floor(pos))
    frac = pos - i
    if i + 1 >= len(sorted_xs):
        return sorted_xs[-1]
    return sorted_xs[i] + (sorted_xs[i + 1] - sorted_xs[i]) * frac


def _ci(values: list[float], level: float) -> tuple[float | None, float | None]:
    vals = sorted(v for v in values if v is not None and not math.isnan(v))
    if not vals:
        return None, None
    a = (1 - level) / 2
    return _quantile(vals, a), _quantile(vals, 1 - a)


def cluster_bootstrap(items: Sequence[T], stat: Callable[[Sequence[T]], float | None],
                      n: int = DEFAULT_RESAMPLES, seed: int = 0, level: float = 0.95) -> Estimate:
    """items（試行のリスト）を復元抽出して stat を計算し、percentile 法の信頼区間を出す。"""
    items = list(items)
    if not items:
        return Estimate(None, None, None, 0)
    value = stat(items)
    rng = random.Random(seed)
    k = len(items)
    boots = [stat([items[rng.randrange(k)] for _ in range(k)]) for _ in range(n)]
    lo, hi = _ci(boots, level)
    return Estimate(value, lo, hi, k)


def _two_sample(a, b, combine, stat, n, seed, level) -> Estimate:
    a, b = list(a), list(b)
    if not a or not b:
        return Estimate(None, None, None, min(len(a), len(b)))
    sa, sb = stat(a), stat(b)
    value = combine(sa, sb)
    rng = random.Random(seed)
    boots = []
    for _ in range(n):
        ra = stat([a[rng.randrange(len(a))] for _ in a])
        rb = stat([b[rng.randrange(len(b))] for _ in b])
        boots.append(combine(ra, rb))
    lo, hi = _ci(boots, level)
    return Estimate(value, lo, hi, min(len(a), len(b)))


def diff_bootstrap(a: Sequence[T], b: Sequence[T], stat: Callable[[Sequence[T]], float | None],
                   n: int = DEFAULT_RESAMPLES, seed: int = 0, level: float = 0.95) -> Estimate:
    """stat(b) − stat(a) とその信頼区間（a と b を別々に復元抽出）。"""
    def combine(x, y):
        return None if x is None or y is None else y - x
    return _two_sample(a, b, combine, stat, n, seed, level)


def ratio_bootstrap(a: Sequence[T], b: Sequence[T], stat: Callable[[Sequence[T]], float | None],
                    n: int = DEFAULT_RESAMPLES, seed: int = 0, level: float = 0.95) -> Estimate:
    """stat(b) / stat(a) とその信頼区間。"""
    def combine(x, y):
        return None if x is None or y is None or x == 0 else y / x
    return _two_sample(a, b, combine, stat, n, seed, level)


def equivalence(diff: Estimate, margin: float) -> str:
    """差の信頼区間と許容幅 ±margin から、"equivalent" / "different" / "inconclusive" を返す。

    equivalent   : 信頼区間がまるごと [-margin, +margin] の中
    different    : 信頼区間がまるごと許容幅の外（片側）
    inconclusive : それ以外（試行を増やすか、結論を保留する）
    """
    if diff.lo is None or diff.hi is None:
        return "inconclusive"
    if -margin <= diff.lo and diff.hi <= margin:
        return "equivalent"
    if diff.lo > margin or diff.hi < -margin:
        return "different"
    return "inconclusive"


def permutation_p(a: Sequence[float], b: Sequence[float], n: int = DEFAULT_RESAMPLES,
                  seed: int = 0) -> float | None:
    """試行ごとの値の平均の差の並べ替え検定（両側）。"""
    a = [x for x in a if x is not None]
    b = [x for x in b if x is not None]
    if not a or not b:
        return None
    obs = abs(sum(b) / len(b) - sum(a) / len(a))
    pool = a + b
    rng = random.Random(seed)
    hits = 0
    for _ in range(n):
        rng.shuffle(pool)
        pa, pb = pool[:len(a)], pool[len(a):]
        if abs(sum(pb) / len(pb) - sum(pa) / len(pa)) >= obs - 1e-12:
            hits += 1
    return (hits + 1) / (n + 1)


def holm(pvalues: Sequence[float | None]) -> list[float | None]:
    """Holm 法で補正した p 値（None はそのまま）。"""
    idx = sorted((p, i) for i, p in enumerate(pvalues) if p is not None)
    m = len(idx)
    out: list[float | None] = [None] * len(pvalues)
    running = 0.0
    for rank, (p, i) in enumerate(idx):
        running = max(running, min(1.0, (m - rank) * p))
        out[i] = running
    return out


def wilson(k: int, n: int, level: float = 0.95) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    z = NormalDist().inv_cdf(1 - (1 - level) / 2)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return center - half, center + half


def sample_size(p1: float, p2: float, alpha: float = 0.05, power: float = 0.8,
                per_run: int = 20, rho: float = 0.05) -> dict:
    """2 つの比率の差を検出するのに要るメッセージ数と試行数（experiment_plan.md §7.3）。

    n = (z_{1-α/2} + z_{power})² (p₁q₁ + p₂q₂) / Δ²、試行内の相関の補正 DEFF = 1 + (m − 1)ρ
    """
    nd = NormalDist()
    z = nd.inv_cdf(1 - alpha / 2) + nd.inv_cdf(power)
    delta = p2 - p1
    n_indep = z * z * (p1 * (1 - p1) + p2 * (1 - p2)) / (delta * delta)
    deff = 1 + (per_run - 1) * rho
    n_msgs = n_indep * deff
    return {"n_messages_independent": n_indep, "deff": deff, "n_messages": n_msgs,
            "n_runs": math.ceil(n_msgs / per_run), "per_run": per_run}


# ── 指標を試行のリストから計算する関数（report.py で使う） ──
def pooled(numer: str, denom: str) -> Callable[[Sequence[dict]], float | None]:
    """試行ごとの件数を足してから割る（メッセージ数で重みをつけた比率）。"""
    def f(rows: Sequence[dict]) -> float | None:
        d = sum(r[denom] or 0 for r in rows)
        return sum(r[numer] or 0 for r in rows) / d if d else None
    return f


def mean_of(key: str) -> Callable[[Sequence[dict]], float | None]:
    def f(rows: Sequence[dict]) -> float | None:
        xs = [r[key] for r in rows if r.get(key) is not None]
        return sum(xs) / len(xs) if xs else None
    return f
