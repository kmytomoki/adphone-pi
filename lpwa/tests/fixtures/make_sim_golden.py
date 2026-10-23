# -*- coding: utf-8 -*-
"""
シミュレータの回帰用のゴールデン値を作る。

障害（sim/faults.py）を指定しないときに、シミュレーションの結果が障害モデルを
入れる前とまったく同じであることを tests/test_sim_faults.py で確かめるための値。
シミュレータの無線・ルーティングを意図して変えたときだけ作り直すこと。

    cd Raspberry/lpwa && python3 tests/fixtures/make_sim_golden.py
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402

GOLDEN_PATH = os.path.join(HERE, "sim_golden.json")

# python3 -m sim の既定値と同じ
_V1 = {"ttl": 3, "relay_jitter": 0.5, "announce_interval": 300.0}
_V2 = {"hop_limit": 3, "slots_per_neighbor": 2.0, "rssi_span": 3.0, "cancel_threshold": 1,
       "sf": 7, "group_key": bytes(range(32)), "announce_interval": 900.0}

CASES = [
    (router, scenario, seed)
    for router in ("flood_v1", "managed_v2", "routed_v2")
    for scenario, seed in (("line5", 1), ("random20", 1), ("pairs20f", 1))
]


def run_case(router: str, scenario: str, seed: int) -> dict:
    params = _V1 if router == "flood_v1" else _V2
    return run_scenario(SCENARIOS[scenario], router, seed, dict(params))


def case_name(router: str, scenario: str, seed: int) -> str:
    return "{}/{}/{}".format(router, scenario, seed)


def main() -> int:
    golden = {case_name(*c): run_case(*c) for c in CASES}
    with open(GOLDEN_PATH, "w", encoding="utf-8") as f:
        json.dump(golden, f, ensure_ascii=False, indent=1, sort_keys=True)
    print("保存: {}（{} 件）".format(GOLDEN_PATH, len(golden)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
