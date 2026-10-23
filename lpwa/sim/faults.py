# -*- coding: utf-8 -*-
"""
sim/faults.py  ―  シミュレーションに入れる障害（リンクの途絶・ノードの停止と再起動）

    LinkOutage        : 決めた時刻から決めた長さだけ、指定したリンクを切る
    RandomLinkOutage  : リンクごとに「つながる/切れる」を指数分布の長さで交互に繰り返す
    NodeStop          : ノードを止める。down_for を指定すればその後に再起動する

時刻はすべて「ウォームアップの終わり」からの秒で書く（送信の始まりに合わせるため）。
リンクの指定:
    [(2, 4), (3, 4)]  そのリンク（向きは区別しない）
    "isolate:4"       ノード 4 と他の全ノードのあいだ（4 を切り離す）
    "all"             直接届くすべてのリンク（RandomLinkOutage 向け）
ノードの指定:
    3                 そのノード
    "central"         直接届く相手が多い順に、止めても残りがつながったままのノード
                      （同じシナリオで複数書けば、上から順に別のノードを選ぶ）

障害の時刻表は、シナリオの乱数とは別の乱数（seed から作る）で作る。障害を足しても
ノードの配置・送信の時刻・電波のばらつきが変わらないようにするため。
"""
from __future__ import annotations

import random
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Callable, Iterable, Union

LinkSpec = Union[str, list]
NodeSpec = Union[int, str]


@dataclass
class LinkOutage:
    links: LinkSpec
    start: float
    duration: float


@dataclass
class RandomLinkOutage:
    links: LinkSpec
    mean_up: float
    mean_down: float
    start: float = 0.0
    end: float | None = None       # None ならシミュレーションの終わりまで


@dataclass
class NodeStop:
    node: NodeSpec
    at: float
    down_for: float | None = None  # None なら復帰しない


Fault = Union[LinkOutage, RandomLinkOutage, NodeStop]

_TYPES = {"link_outage": LinkOutage, "random_link_outage": RandomLinkOutage, "node_stop": NodeStop}


def load_faults(items: Iterable[dict]) -> list[Fault]:
    """JSON（dict のリスト）から障害を読む。各要素は "type" と各クラスのフィールドを持つ。

        [{"type": "link_outage", "links": "isolate:4", "start": 300, "duration": 600},
         {"type": "node_stop", "node": "central", "at": 300, "down_for": 600}]
    """
    out: list[Fault] = []
    for item in items:
        item = dict(item)
        kind = item.pop("type", None)
        if kind not in _TYPES:
            raise ValueError("障害の type は {} のいずれか（現在 {}）".format("/".join(_TYPES), kind))
        out.append(_TYPES[kind](**item))
    return out


def _key(a: int, b: int) -> frozenset[int]:
    return frozenset((a, b))


@dataclass
class ResolvedStop:
    node: int
    at: float                      # 絶対時刻（シミュレーション時刻）
    down_for: float | None


@dataclass
class FaultSchedule:
    """障害を絶対時刻に直したもの。Medium と Simulator が参照する。"""
    _down: dict[frozenset[int], list[tuple[float, float]]] = field(default_factory=dict)
    stops: list[ResolvedStop] = field(default_factory=list)
    first_start: float | None = None   # 最初の障害が始まる時刻（指標の「障害中/後」の区切り）

    def add_down(self, a: int, b: int, t0: float, t1: float) -> None:
        if t1 <= t0:
            return
        self._down.setdefault(_key(a, b), []).append((t0, t1))
        self._mark(t0)

    def _mark(self, t: float) -> None:
        if self.first_start is None or t < self.first_start:
            self.first_start = t

    def finalize(self) -> None:
        """途絶区間を時刻順に並べ、重なりをまとめる（is_down の二分探索のため）。"""
        for k, spans in self._down.items():
            spans.sort()
            merged: list[tuple[float, float]] = []
            for t0, t1 in spans:
                if merged and t0 <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], t1))
                else:
                    merged.append((t0, t1))
            self._down[k] = merged
        self.stops.sort(key=lambda s: s.at)

    @property
    def has_link_faults(self) -> bool:
        return bool(self._down)

    def is_down(self, a: int, b: int, t0: float, t1: float) -> bool:
        """リンク a–b が [t0, t1] のどこかで切れていれば True。"""
        spans = self._down.get(_key(a, b))
        if not spans:
            return False
        i = bisect_right(spans, (t1, float("inf"))) - 1
        # spans[i] は始まりが t1 以下の最後の区間。それ以前の区間は spans[i] より前に終わる
        return i >= 0 and spans[i][1] > t0

    def down_spans(self, a: int, b: int) -> list[tuple[float, float]]:
        return list(self._down.get(_key(a, b), []))


def compile_faults(faults: list[Fault], nodes: list[int], neighbors: Callable[[int], list[int]],
                   central: Callable[[int, list[int]], int | None], base: float, horizon: float,
                   seed: int) -> FaultSchedule:
    """障害の指定を絶対時刻の時刻表にする。

    neighbors(a)          : a と直接届くノード（"all" の解決用）
    central(n, excluded)  : excluded 以外で "central" に当たるノード（なければ None）
    base                  : ウォームアップの終わり（障害の時刻の基準）
    horizon               : シミュレーションの終わり
    """
    rng = random.Random("{}-faults".format(seed))
    sched = FaultSchedule()
    chosen: list[int] = []
    for f in faults:
        if isinstance(f, LinkOutage):
            for a, b in _resolve_links(f.links, nodes, neighbors):
                sched.add_down(a, b, base + f.start, base + f.start + f.duration)
        elif isinstance(f, RandomLinkOutage):
            if f.mean_up <= 0 or f.mean_down <= 0:
                raise ValueError("mean_up / mean_down は正の値")
            end = horizon if f.end is None else base + f.end
            for a, b in _resolve_links(f.links, nodes, neighbors):
                t = base + f.start + rng.expovariate(1.0 / f.mean_up)
                while t < end:
                    d = rng.expovariate(1.0 / f.mean_down)
                    sched.add_down(a, b, t, min(end, t + d))
                    t += d + rng.expovariate(1.0 / f.mean_up)
        elif isinstance(f, NodeStop):
            node = _resolve_node(f.node, nodes, central, chosen)
            chosen.append(node)
            sched.stops.append(ResolvedStop(node, base + f.at, f.down_for))
            sched._mark(base + f.at)
        else:
            raise TypeError("未知の障害: {!r}".format(f))
    sched.finalize()
    return sched


def resolve_stop_nodes(faults: list[Fault], nodes: list[int],
                       central: Callable[[int, list[int]], int | None]) -> list[int]:
    """NodeStop が止めるノードを、compile_faults と同じ規則で先に求める（送受信の端点から外すため）。"""
    chosen: list[int] = []
    for f in faults:
        if isinstance(f, NodeStop):
            chosen.append(_resolve_node(f.node, nodes, central, chosen))
    return chosen


def _resolve_links(spec: LinkSpec, nodes: list[int],
                   neighbors: Callable[[int], list[int]]) -> list[tuple[int, int]]:
    if isinstance(spec, str):
        if spec == "all":
            return sorted({tuple(sorted((a, b))) for a in nodes for b in neighbors(a)})
        if spec.startswith("isolate:"):
            n = int(spec.split(":", 1)[1])
            if n not in nodes:
                raise ValueError("isolate の対象 {} はシナリオにいません".format(n))
            return [(n, b) for b in nodes if b != n]
        raise ValueError("リンクの指定が不正: {!r}".format(spec))
    links = []
    for pair in spec:
        a, b = (int(x) for x in pair)
        if a not in nodes or b not in nodes or a == b:
            raise ValueError("リンクの指定が不正: {!r}".format(pair))
        links.append((a, b))
    return links


def _resolve_node(spec: NodeSpec, nodes: list[int], central: Callable[[int, list[int]], int | None],
                  chosen: list[int]) -> int:
    if isinstance(spec, str):
        if spec != "central":
            raise ValueError("ノードの指定が不正: {!r}".format(spec))
        node = central(len(chosen) + 1, chosen)
        if node is None:
            raise ValueError("止められる中継の要のノードが見つかりません")
        return node
    node = int(spec)
    if node not in nodes:
        raise ValueError("ノード {} はシナリオにいません".format(node))
    return node
