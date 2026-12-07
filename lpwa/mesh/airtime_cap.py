# -*- coding: utf-8 -*-
"""
mesh/airtime_cap.py  ―  1 台の送信時間の上限（ARIB STD-T108 の「どの 1 時間をとっても 360 秒」）

ルーター（mesh/router.py ManagedFloodRouter._tx）が送信のたびに使う。上限の扱い方は
airtime_cap_mode で選ぶ:

    legacy   : 既定。これまでと同じ。managed_v2 は上限なし。routed_v2 は直近の送信時間が
               予算 × budget_ratio を超えたらフラッディングの中継だけをやめる（mesh/reliable.py）
    priority : すべての送信に上限をかける。送るとその種類の枠を超える送信は捨てる
                 - フラッディングの中継（ANNOUNCE の中継も）        : 予算 × budget_ratio（既定 80%）
                 - 自分のメッセージ・再送・DIRECT の転送・ANNOUNCE   : 予算 × data_ratio（既定 95%）
                 - ACK・NACK・区間の ACK                             : 予算の 100%
               ACK を最後まで残すのは、ACK を落とすと相手がデータを再送して、かえって電波を使うため

「直近」は送信を始めた時刻からさかのぼって airtime_window 秒（既定 3600）。送信を始める時点で
「窓の中の送信時間 + これから送る分 ≤ 枠」を確かめるので、どの窓をとっても上限を超えない
（E220 の送信待ち・キャリアセンスで実際の送信が少し遅れる分の誤差はある）。
"""
from __future__ import annotations

from collections import deque

from . import packet as P

CAP_MODES = ("legacy", "priority")

TIER_RELAY = "relay"
TIER_DATA = "data"
TIER_CONTROL = "control"
TIERS = (TIER_RELAY, TIER_DATA, TIER_CONTROL)

_CONTROL_TYPES = (P.TYPE_ACK, P.TYPE_NACK, P.TYPE_HOP_ACK)


def tier_of(pkt: P.Packet, own_addr: int) -> str:
    """送信の種類（上限のどの枠を使うか）。"""
    if pkt.type in _CONTROL_TYPES:
        return TIER_CONTROL
    if not pkt.is_direct and pkt.src != own_addr:
        return TIER_RELAY        # フラッディングの中継
    return TIER_DATA


# 電波の使用量メーター（docs/research/node_presence_and_airtime_meter.md §3）の内訳の種類
USE_OWN = "own"            # 自分のメッセージ（1 回目）
USE_RETRY = "retry"        # 自分のメッセージの再送（端から端・区間）
USE_RELAY = "relay"        # 他のノードのパケットの中継（フラッディング・DIRECT の転送・ANNOUNCE の中継）
USE_ACK = "ack"            # 受信確認（ACK・NACK・区間の ACK）
USE_ANNOUNCE = "announce"  # 自分の自己紹介（ANNOUNCE・鍵の要求）
USES = (USE_OWN, USE_RETRY, USE_RELAY, USE_ACK, USE_ANNOUNCE)


def use_of(pkt: P.Packet, own_addr: int, meta_kind: str) -> str:
    """メーターの内訳の種類。上限の判定（tier_of）とは別で、表示と記録にだけ使う。"""
    if pkt.type in _CONTROL_TYPES:
        return USE_ACK
    if pkt.src != own_addr:
        return USE_RELAY
    if pkt.type == P.TYPE_ANNOUNCE:
        return USE_ANNOUNCE
    if meta_kind == "retry" or pkt.attempt > 0:
        return USE_RETRY
    return USE_OWN


class AirtimeLog:
    """直近 window 秒の送信時間の記録。"""

    def __init__(self, window: float = 3600.0):
        if window <= 0:
            raise ValueError("airtime_window は正の秒数")
        self.window = window
        self._log: deque[tuple[float, float, str]] = deque()

    def add(self, now: float, airtime: float, use: str = "") -> None:
        self._log.append((now, airtime, use))

    def _trim(self, now: float) -> None:
        horizon = now - self.window
        while self._log and self._log[0][0] < horizon:
            self._log.popleft()

    def used(self, now: float) -> float:
        """時刻 now から見て直近 window 秒（境界を含む）に始めた送信の送信時間の合計（秒）。

        legacy の routed_v2 の判定がこれまでと 1 ビットも変わらないよう、毎回足し直す
        （積み上げた合計から引く方式だと丸め誤差で境目の判定が変わりうる）。
        """
        self._trim(now)
        return sum(e[1] for e in self._log)

    # ── メーター用（判定には使わない） ───────────────────────
    def since(self, now: float, sec: float) -> float:
        """直近 sec 秒の送信時間の合計。"""
        self._trim(now)
        return sum(e[1] for e in self._log if e[0] >= now - sec)

    def breakdown(self, now: float) -> dict[str, float]:
        """窓の中の送信時間の種類ごとの合計。"""
        self._trim(now)
        out = {u: 0.0 for u in USES}
        for _, a, u in self._log:
            out[u or USE_OWN] = out.get(u or USE_OWN, 0.0) + a
        return out

    def recovering(self, now: float, within: float) -> float:
        """これから within 秒のあいだに窓から抜ける（= 使える量に戻る）送信時間の合計。"""
        self._trim(now)
        edge = now - self.window + within
        return sum(e[1] for e in self._log if e[0] < edge)

    def per_bin(self, now: float, bin_sec: float = 60.0) -> list[float]:
        """窓を bin_sec 秒ごとに区切った送信時間（古い順。最後が今を含む区間）。"""
        self._trim(now)
        n = max(1, int(round(self.window / bin_sec)))
        bins = [0.0] * n
        for t, a, _ in self._log:
            i = n - 1 - int((now - t) // bin_sec)
            if 0 <= i < n:
                bins[i] += a
        return bins
