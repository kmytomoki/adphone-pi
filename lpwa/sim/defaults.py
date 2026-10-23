# -*- coding: utf-8 -*-
"""
sim/defaults.py  ―  シミュレーションのルーター設定の既定値（python3 -m sim と sim.experiments で共通）
"""
from __future__ import annotations

# シミュレーション用の共通グループ鍵（ブロードキャストを送るため）
SIM_GROUP_KEY = bytes(range(32))


def router_params(router: str, *, ttl: int = 3, jitter_ms: int = 500, hop_limit: int = 3,
                  slots_per_neighbor: float = 2.0, rssi_span: float = 3.0, cancel: int = 1,
                  sf: int = 7, announce_sec: float | None = None) -> dict:
    """ルーターに渡す既定の設定。announce_sec が None なら flood_v1 は 300 秒、v2 は 900 秒（0 で送らない）。"""
    if router == "flood_v1":
        return {"ttl": ttl, "relay_jitter": jitter_ms / 1000.0,
                "announce_interval": 300.0 if announce_sec is None else (announce_sec or None)}
    return {"hop_limit": hop_limit, "slots_per_neighbor": slots_per_neighbor, "rssi_span": rssi_span,
            "cancel_threshold": cancel, "sf": sf, "group_key": SIM_GROUP_KEY,
            "announce_interval": 900.0 if announce_sec is None else (announce_sec or None)}
