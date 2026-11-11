#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
experiments/sim/build_defs.py  ―  シミュレーション実験 E1〜E3 の定義（JSON）を作る（P1-5）

    cd Raspberry/lpwa && python3 experiments/sim/build_defs.py     # E1.json・E2.json・E3.json を書く

条件・比較・判定の基準は docs/research/experiment_plan.md §2・§3・§7.2 と research_plan.md §5。
**定義は実行の前にコミットする**（結果を見てから条件や基準を変えないため）。

方式（experiment_plan.md §1.1）:
    M1 / M1+ : managed_v2。relays に挙げたノードだけ ROUTER、ほかは CLIENT_MUTE
    M2       : managed_v2。全ノード CLIENT
    M2A      : routed_v2 で direct_attempts = 0（C'。全員で中継 + 受信確認・再送。経路は使わない。E3c のみ）
    M3       : routed_v2。E2 では送信箱を通すが送り直さない（noretry）、E1・E3 では送信箱なし
    M4       : routed_v2 + 送信箱で送り直す（on）
トポロジ: T1 line3 / T2 diamond4 / T3 ladder6 / T4 random20（鍵は事前に配る）
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

COMMON = {"seeds": 50, "taus": [30, 120, 600, 3600], "margin": 0.03, "resamples": 10000, "report_seed": 0,
          "radio": "校正前（sim/radio.py RadioParams の代表値）"}

TOPO = {"T1": "line3", "T2": "diamond4", "T3": "ladder6", "T4": "random20"}
DEST = {"T1": 3, "T2": 4}                 # E2 で切り離す宛先
T_R = {"T1": 181, "T2": 224}              # ルーターがあきらめるまでの時間（experiment_plan.md §2.1）


def _method(method: str, relays=None, store_forward: str = "off") -> dict:
    if method in ("M1", "M1+"):
        return {"router": "managed_v2", "relays": relays}
    if method == "M2":
        return {"router": "managed_v2"}
    return {"router": "routed_v2", "store_forward": store_forward}


def build_e1() -> dict:
    relays = {"T1": {"M1": [2]},
              "T2": {"M1": [2], "M1+": [2, 3]},
              "T3": {"M1": [2, 4], "M1+": [2, 3, 4, 5]},
              "T4": {"M1": "k_min", "M1+": "k_plus"}}
    stop = {"T1": {"type": "node_stop", "node": 2, "at": 300},
            "T2": {"type": "node_stop", "node": 2, "at": 300},
            "T3": {"type": "node_stop", "node": 2, "at": 300},
            "T4": {"type": "node_stop", "node": "central", "at": 200}}
    conds = []
    for t in ("T1", "T2", "T3", "T4"):
        for m in list(relays[t]) + ["M2", "M3"]:
            for fault in ("none", "stop"):
                c = {"condition": "E1-{}-{}-{}".format(t, m, fault), "scenario": TOPO[t],
                     **_method(m, relays[t].get(m)), "faults": [stop[t]] if fault == "stop" else []}
                if t == "T4":
                    c["prekeyed"] = True
                conds.append(c)
    compare = [["E1-T4-M1+-stop", "E1-T4-M2-stop"],      # H1 の判定
               ["E1-T2-M1+-stop", "E1-T2-M2-stop"],      # 中継集合が同じなら同じになるかの確認
               ["E1-T3-M1+-stop", "E1-T3-M2-stop"],
               ["E1-T4-M1+-none", "E1-T4-M2-none"]]      # 平常時のコスト
    compare += [["E1-{}-M1-none".format(t), "E1-{}-M1-stop".format(t)] for t in ("T1", "T2", "T3", "T4")]
    return {"name": "E1", **COMMON, "conditions": conds, "compare": compare,
            "description": "H1: 中継の冗長度（M1 / M1+ / M2、参考 M3）と中継ノードの停止",
            "criteria": {
                "H1": "E1-T4-M1+-stop と E1-T4-M2-stop: 到達率の差（M2 − M1+）の 95% 信頼区間が ±0.03 に収まり"
                      "（equivalent）、かつ届いた 1 件あたりの電波占有時間の比（M2 / M1+）の 95% 信頼区間の下限が 1.2 を"
                      "超えれば支持。差が許容幅を超えて M2 が高ければ（different で正）不支持",
                "notes": "T2・T3 では M1+ の中継集合が M2 の中継候補と同じ（送信元と宛先が中継するかだけが違う）ので、"
                         "判定には使わず確認に使う。M3 は 2 要因以上違うので参考"}}


def build_e2() -> dict:
    conds = []
    compare = []
    for t in ("T1", "T2"):
        tr = T_R[t]
        for d in (0, round(0.5 * tr / 10) * 10, round(2 * tr / 10) * 10, 600, 1800, 3600):
            names = []
            for m, sf in (("M3", "noretry"), ("M4", "on")):
                name = "E2-{}-D{:04d}-{}".format(t, d, m)
                faults = ([{"type": "link_outage", "links": "isolate:{}".format(DEST[t]), "start": 60,
                            "duration": d}] if d else [])
                conds.append({"condition": name, "scenario": TOPO[t], **_method(m, store_forward=sf),
                              "faults": faults, "drain": d + 4200})
                names.append(name)
            compare.append(names)
    for down in (0, 60, 300, 900):
        names = []
        for m, sf in (("M3", "noretry"), ("M4", "on")):
            name = "E2-T4-R{:04d}-{}".format(down, m)
            faults = ([{"type": "random_link_outage", "links": "all", "mean_up": 1800, "mean_down": down}]
                      if down else [])
            conds.append({"condition": name, "scenario": TOPO["T4"], **_method(m, store_forward=sf),
                          "faults": faults, "drain": 5400, "prekeyed": True})
            names.append(name)
        compare.append(names)
    return {"name": "E2", **COMMON, "margin": 0.02, "conditions": conds, "compare": compare,
            "description": "H2: 送信箱の送り直し（M3 noretry / M4 on）とリンクの途絶の長さ",
            "criteria": {
                "H2": "途絶 D < T_r（T1 は 0・90 秒、T2 は 0・110 秒）では M3 と M4 の最終到達率の差の 95% 信頼区間が"
                      "±0.02 に入る。D > T_r では M4 − M3 の信頼区間が 0 を含まず正、締切 τ < D の到達率は差がない"
                      "（信頼区間が 0 を含む）、M4 の遅延の中央値は D とともに増える。重複（dup_app）は M4 ≥ M3",
                "notes": "T4 はランダムな断続（つながる平均 1800 秒、切れる平均 60 / 300 / 900 秒）での頑健さの確認。"
                         "T_r は experiment_plan.md §2.1 の校正前の値"}}


def build_e3() -> dict:
    conds = []
    compare = []
    for t, m1 in (("T2", [2]), ("T4", "k_min")):
        for iv in (60, 20, 5, 2):
            n = 1800 // iv
            names = {}
            for m in ("M1", "M2", "M3"):
                name = "E3-{}-I{:02d}-{}".format(t, iv, m)
                c = {"condition": name, "scenario": TOPO[t], **_method(m, m1 if m == "M1" else None),
                     "messages": n, "mean_interval": iv}
                if t == "T4":
                    c["prekeyed"] = True
                conds.append(c)
                names[m] = name
            compare.append([names["M2"], names["M3"]])
    return {"name": "E3", **COMMON, "conditions": conds, "compare": compare,
            "description": "H3: 負荷（送信間隔 60 / 20 / 5 / 2 秒、試行の長さ約 30 分）と M2 / M3（参考 M1）",
            "criteria": {
                "H3": "M3 − M2 の最終到達率の差が、送信間隔が短くなるにつれて単調に縮む（各間隔の差の 95% 信頼区間で示す）。"
                      "縮む負荷の範囲を示せれば支持、試した範囲で縮まなければ不支持",
                "notes": "M2 と M3 は ACK・再送と経路の決め方の 2 要因が違うので、差の原因をどちらかに帰属させない。"
                         "送信予算（仮の 360 s/h）との比を一緒に示す"}}


E3C_METHODS = ("M2", "M2A", "M3")


def build_e3c() -> dict:
    """E3 の M2 と M3 の差を 2 要因に分ける。M2 と M3 は「受信確認・再送」と「経路の決め方」の 2 つが違う
    （results_sim.md §4）ので、間に M2A（C'）を入れる。

    M2A = routed_v2 で direct_attempts = 0。学んだ経路を一度も使わず、毎回 WANT_ACK つきの管理型フラッディングで
    送る。ACK の回数・タイムアウト・ACK の戻り方（届いた道筋の逆）・一斉送信の暗黙の ACK・送信予算は M3 と同じ。
        M2 → M2A: 受信確認・再送のしくみ全体（個別宛ての ACK・再送、一斉送信の 1 回の送り直し、送信予算）
        M2A → M3: 個別宛てのデータの経路の決め方だけ
    負荷・トポロジ・seed は E3 と同じ。M2・M3 も同じ版のコードで回し直す（E3 との一致で再現性も確かめる）。"""
    conds = []
    compare = []
    for t in ("T2", "T4"):
        for iv in (60, 20, 5, 2):
            names = {}
            for m in E3C_METHODS:
                name = "E3c-{}-I{:02d}-{}".format(t, iv, m)
                c = {"condition": name, "scenario": TOPO[t], **_method("M3" if m == "M2A" else m),
                     "messages": 1800 // iv, "mean_interval": iv}
                if m == "M2A":
                    c["router_overrides"] = {"direct_attempts": 0}
                if t == "T4":
                    c["prekeyed"] = True
                conds.append(c)
                names[m] = name
            compare += [[names["M2"], names["M2A"]], [names["M2A"], names["M3"]], [names["M2"], names["M3"]]]
    return {"name": "E3c", **COMMON, "conditions": conds, "compare": compare,
            "description": "E3 の M3 − M2 を、受信確認・再送（M2A − M2）と経路の決め方（M3 − M2A）に分ける",
            "criteria": {
                "E3c": "新しい仮説は立てない。送信間隔ごとに最終到達率の差 M2A − M2（受信確認・再送の寄与）と"
                       " M3 − M2A（経路の決め方の寄与）を 95% 信頼区間で示し、信頼区間が 0 を含まなければ"
                       "その要因の効果ありとする。H3 の判定は E3 のまま変えない",
                "notes": "M2 → M2A には一斉送信（T4 の約 3 割）の 1 回の送り直しと送信予算（仮の 360 s/h の 80% で"
                         "フラッディングの中継を止める）も含まれるので、送り直しの回数（broadcast_retries）と"
                         "予算で止めた中継の数（budget_drops）を並べて示す。M2A の DIRECT のデータ送信（direct_sent）が"
                         " 0 であることを確かめる"}}


E3CAP_VARIANTS = {
    # 規則どおり: どの 1 時間をとっても 360 秒（ARIB STD-T108。今の E220 の設定に本当にかかるかは未確認, R-02）
    "H": {"airtime_cap_mode": "priority", "airtime_budget": 360.0, "airtime_window": 3600.0},
    # 比例版: どの 30 分をとっても 180 秒。E3 の 1 試行（約 34 分）は 1 時間より短く、規則どおりだと試行の中で
    # 予算を前借りできるので、ずっと混んでいる状態（平均 360 秒/時）の近似として上限を試行の長さに合わせて縮める
    "P": {"airtime_cap_mode": "priority", "airtime_budget": 180.0, "airtime_window": 1800.0},
}


def build_e3cap() -> dict:
    """E3 を送信時間の上限ありでやり直す（中間発表の外部レビューの指摘。results_sim.md §5.3）。

    E3 では送信予算が「80% を超えたらフラッディングの中継をやめる」だけだったので、T2・2 秒間隔の M3 で
    1 台の送信時間が 1,310 秒/時に達した。E3cap では airtime_cap_mode="priority"（mesh/airtime_cap.py）で
    M1・M2・M3 のすべての送信に上限をかける（中継 80%・自分のメッセージ／再送／DIRECT の転送 95%・
    ACK 100%。超える送信は捨てる）。上限以外の条件（トポロジ・負荷・方式・seed）は E3 と同じ。"""
    base = build_e3()
    conds = []
    compare = []
    for v, overrides in E3CAP_VARIANTS.items():
        for c in base["conditions"]:
            conds.append({**c, "condition": c["condition"].replace("E3-", "E3cap-{}-".format(v), 1),
                          "router_overrides": dict(overrides)})
        compare += [[a.replace("E3-", "E3cap-{}-".format(v), 1), b.replace("E3-", "E3cap-{}-".format(v), 1)]
                    for a, b in base["compare"]]
    return {"name": "E3cap", **COMMON, "conditions": conds, "compare": compare,
            "description": "E3 を送信時間の上限あり（H: どの 1 時間でも 360 秒 / P: どの 30 分でも 180 秒）でやり直す",
            "criteria": {
                "H3": "E3 と同じ基準を、上限ありの H と P それぞれに当てはめる: M3 − M2 の最終到達率の差が、"
                      "送信間隔が短くなるにつれて単調に縮む（各間隔の差の 95% 信頼区間で示す）。縮む負荷の範囲を"
                      "示せれば支持、試した範囲で縮まなければ不支持",
                "cap_check": "実装の確認: すべての試行で、1 台の送信時間の「どの窓をとっても」の最大が、H では"
                             " max_airtime_any_hour ≤ 360 秒、P では max_airtime_any_30min ≤ 180 秒（E220 の送信待ちで"
                             "実際の開始が遅れる分として 1 パケット 0.2 秒まで許す）。超えた試行があれば結果を使わない",
                "notes": "上限なしの E3 との差（同じ方式・トポロジ・間隔・seed）は記述として示し、判定には使わない。"
                         "上限で捨てた送信の数（router_stats の cap_drops_relay / data / control）を並べて示す。"
                         "M2 と M3 は 2 要因が違うので、差の原因をどちらかに帰属させない（E3 と同じ）。"
                         "結果は「上限がかかる場合」の評価（E220 の今の設定に 360 秒の上限がかかるかは未確認, R-02）"}}


def main() -> int:
    for build in (build_e1, build_e2, build_e3, build_e3c, build_e3cap):
        d = build()
        path = os.path.join(HERE, d["name"] + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print("{}: 条件 {} 個・比較 {} 組 → {}".format(d["name"], len(d["conditions"]), len(d["compare"]), path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
