# -*- coding: utf-8 -*-
"""
ルーティングシミュレータの CLI

    cd Raspberry/lpwa
    python3 -m sim                                  # 全シナリオ × flood_v1 × 5 seed
    python3 -m sim --scenario random20 --seeds 10
    python3 -m sim --ttl 5 --jitter-ms 1000
    python3 -m sim --lbt -80                        # キャリアセンスあり
    python3 -m sim --json baseline.json             # 結果を保存（アルゴリズム比較用）
    python3 -m sim --router managed_v2              # Phase 3 の管理型フラッディング
    python3 -m sim --router managed_v2 --routers 3  # 直接届く相手が多い 3 台を ROUTER 役に

研究用（docs/research/experiment_plan.md）:
    python3 -m sim --router routed_v2 --scenario diamond4 --faults faults.json --messages-out m.jsonl
    python3 -m sim --router managed_v2 --scenario diamond4 --default-role CLIENT_MUTE --role 2=ROUTER  # M1
    python3 -m sim --router routed_v2 --scenario line3 --faults f.json --store-forward on --drain 3600  # M4
"""
from __future__ import annotations

import argparse
import json
import sys

from mesh import ROUTERS
from mesh.identity import ROLES

from .faults import load_faults
from .metrics import DEFAULT_TAUS
from .radio import CUT_MODES, RadioParams
from .scenarios import DEFAULT_SCENARIOS, SCENARIOS, STORE_FORWARD, run_scenario

_AVG_KEYS = [
    "unicast_delivery", "unicast_delivery_within_ttl", "unicast_beyond_ttl",
    "broadcast_reach", "tx_per_unicast", "tx_per_broadcast",
    "airtime_per_unicast", "airtime_per_broadcast",
    "latency_p50", "latency_p95", "collision_rate", "max_airtime_per_hour",
]


def _avg(results: list[dict], key: str):
    xs = [r[key] for r in results if r.get(key) is not None]
    return sum(xs) / len(xs) if xs else None


def _avg_tau(results: list[dict], tau: str):
    xs = [r["unicast_delivery_by_tau"][tau] for r in results
          if r["unicast_delivery_by_tau"].get(tau) is not None]
    return sum(xs) / len(xs) if xs else None


def _fmt(v, kind: str) -> str:
    if v is None:
        return "-"
    if kind == "pct":
        return "{:5.1f}%".format(v * 100)
    if kind == "sec":
        return "{:5.2f}s".format(v)
    return "{:6.1f}".format(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m sim", description="ADREN ルーティングシミュレータ")
    ap.add_argument("--scenario", choices=[*SCENARIOS, "all"], default="all")
    ap.add_argument("--router", choices=list(ROUTERS), default="flood_v1")
    ap.add_argument("--seeds", type=int, default=5, help="seed 1〜N で繰り返して平均する")
    g1 = ap.add_argument_group("flood_v1")
    g1.add_argument("--ttl", type=int, default=3)
    g1.add_argument("--jitter-ms", type=int, default=500, help="中継前のランダム遅延の上限")
    g2 = ap.add_argument_group("managed_v2")
    g2.add_argument("--hop-limit", type=int, default=3, help="中継回数の上限（届くのは +1 ホップ）")
    g2.add_argument("--slots-per-neighbor", type=float, default=2.0,
                    help="中継の待ち窓 = スロット × 隣ノード数 × この値")
    g2.add_argument("--rssi-span", type=float, default=3.0,
                    help="電波が強い受信ほど窓を最大 2^この値 倍に広げる")
    g2.add_argument("--cancel", type=int, default=1, help="この回数ほかの中継を聞いたら取りやめる")
    g2.add_argument("--routers", type=int, default=0, help="ROUTER 役にする台数")
    ap.add_argument("--announce-sec", type=float,
                    help="ANNOUNCE 間隔（0 で送らない。既定: flood_v1=300, managed_v2=900）")
    ap.add_argument("--messages", type=int, help="1 回あたりのメッセージ数")
    ap.add_argument("--interval", type=float, help="メッセージ間隔の平均（秒）")
    ap.add_argument("--sf", type=int, default=7)
    ap.add_argument("--lbt", type=float, metavar="DBM", help="キャリアセンスのレベル（例: -80）")
    ap.add_argument("--json", metavar="PATH", help="seed ごとの結果を JSON で保存")
    g3 = ap.add_argument_group("研究用（docs/research/experiment_plan.md）")
    g3.add_argument("--faults", metavar="PATH",
                    help="障害の JSON（sim/faults.py load_faults の形式。リストか {\"faults\": [...]}）")
    g3.add_argument("--cut-mode", choices=CUT_MODES,
                    help="切ったリンクの扱い（既定はシナリオの値。blackout / filter）")
    g3.add_argument("--taus", default=",".join("{:g}".format(t) for t in DEFAULT_TAUS),
                    help="締切つき到達率の締切（秒, カンマ区切り）")
    g3.add_argument("--default-role", choices=ROLES,
                    help="役割の既定（v2 のみ）。例: CLIENT_MUTE と --role で固定中継（M1/M1+）")
    g3.add_argument("--role", action="append", default=[], metavar="ADDR=ROLE",
                    help="ノードごとの役割（v2 のみ。複数可）。例: --role 2=ROUTER")
    g3.add_argument("--messages-out", metavar="PATH",
                    help="メッセージ単位の記録を JSONL で保存（1 行 1 メッセージ）")
    g3.add_argument("--store-forward", choices=STORE_FORWARD, default="off",
                    help="off: Router に直接送る / noretry: 送信箱を通すが送り直さない / on: 送信箱で送り直す")
    g3.add_argument("--retry-base", type=float, default=300.0, help="送信箱の送り直しの最初の間隔（秒）")
    g3.add_argument("--retry-max", type=float, default=3600.0, help="送信箱の送り直しの間隔の上限（秒）")
    g3.add_argument("--hold-sec", type=float, default=24 * 3600, help="送信箱の保持期間（秒）")
    g3.add_argument("--drain", type=float, help="最後のメッセージの後に待つ秒数（シナリオの値を上書き）")
    g3.add_argument("--event-log", metavar="DIR",
                    help="実機と同じ形式のイベントログ（mesh/explog.py）を DIR/<シナリオ>-<ルーター>-s<seed>/ に書く")
    g3.add_argument("--condition", help="条件の名前（例 E1-T2-M2-stop）。結果・ログのヘッダ・--messages-out に書き、"
                                        "分析（python3 -m analysis.report）で試行をまとめるのに使う")
    g3.add_argument("--prekeyed", action=argparse.BooleanOptionalAction, default=None,
                    help="全ノードが互いの鍵を知った状態で始める（v2 のみ。既定はシナリオの値: "
                         "line3 / diamond4 / ladder6 は有効）")
    args = ap.parse_args(argv)

    names = DEFAULT_SCENARIOS if args.scenario == "all" else [args.scenario]
    radio = RadioParams(sf=args.sf, carrier_sense_dbm=args.lbt)
    if args.router == "flood_v1":
        router_params = {
            "ttl": args.ttl,
            "relay_jitter": args.jitter_ms / 1000.0,
            "announce_interval": 300.0 if args.announce_sec is None else (args.announce_sec or None),
        }
        desc = "ttl={}  jitter={}ms".format(args.ttl, args.jitter_ms)
    else:
        router_params = {
            "hop_limit": args.hop_limit,
            "slots_per_neighbor": args.slots_per_neighbor,
            "rssi_span": args.rssi_span,
            "cancel_threshold": args.cancel,
            "sf": args.sf,
            "group_key": bytes(range(32)),   # シミュレーション用の共通グループ鍵
            "announce_interval": 900.0 if args.announce_sec is None else (args.announce_sec or None),
        }
        desc = "hop_limit={}  slots/neighbor={}  rssi_span={}  cancel={}  routers={}".format(
            args.hop_limit, args.slots_per_neighbor, args.rssi_span, args.cancel, args.routers)
    if args.prekeyed and args.router == "flood_v1":
        ap.error("--prekeyed は鍵を持つルーター（managed_v2 / routed_v2）でのみ使えます")
    if args.default_role or args.role:
        if args.router == "flood_v1":
            ap.error("--default-role / --role は v2 のルーター（managed_v2 / routed_v2）でのみ使えます")
        roles = {}
        for item in args.role:
            addr, _, role = item.partition("=")
            role = role.strip().upper()
            if not addr.strip().isdigit() or role not in ROLES:
                ap.error("--role は ADDR=ROLE（ROLE は {}）: {}".format("/".join(ROLES), item))
            roles[int(addr)] = role
        router_params["role"] = args.default_role or "CLIENT"
        router_params["roles"] = roles
        desc += "  role={} {}".format(router_params["role"], roles)
    faults = []
    if args.faults:
        with open(args.faults, encoding="utf-8") as f:
            spec = json.load(f)
        faults = load_faults(spec["faults"] if isinstance(spec, dict) else spec)
        desc += "  faults={}".format(args.faults)
    taus = tuple(float(x) for x in args.taus.split(",") if x.strip())

    print("router={}  {}  announce={}s  SF{}  LBT={}  seeds={}".format(
        args.router, desc, router_params["announce_interval"], args.sf,
        args.lbt if args.lbt is not None else "off", args.seeds))
    print("送信時間: {:.0f}ms（v1 の 30 文字 DATA = 130B）/ {:.0f}ms（v2 = 74B）".format(
        radio.airtime(130) * 1000, radio.airtime(74) * 1000))
    print()
    header = ("シナリオ", "台数", "直径", "ユニ到達", "TTL圏内", "TTL圏外",
              "ブロ到達", "送信/ユニ", "送信/ブロ", "占有/ユニ", "占有/ブロ", "遅延p50", "遅延p95", "衝突率", "最大送信s/h")
    print("  ".join("{:>8}".format(h) for h in header))

    all_results = []
    message_rows: list[dict] = []
    for name in names:
        sc = SCENARIOS[name]
        if args.messages:
            sc.messages = args.messages
        if args.interval:
            sc.mean_interval = args.interval
        results = [run_scenario(sc, args.router, seed, router_params, radio, routers=args.routers,
                                faults=faults, run_no=seed, taus=taus, cut_mode=args.cut_mode,
                                with_records=bool(args.messages_out),
                                store_forward=args.store_forward, retry_base=args.retry_base,
                                retry_max=args.retry_max, hold_sec=args.hold_sec, drain=args.drain,
                                prekeyed=args.prekeyed, event_log_dir=args.event_log,
                                condition=args.condition)
                   for seed in range(1, args.seeds + 1)]
        for r in results:
            run = {"scenario": name, "router": args.router, "seed": r["seed"], "condition": args.condition,
                   "run_id": "{}-{}-s{}".format(name, args.router, r["seed"]),
                   "store_forward": args.store_forward, "fault_start": r["fault_start"],
                   "duration": r["duration"], "max_airtime_per_hour": r["max_airtime_per_hour"]}
            for m in r.pop("messages", []):
                message_rows.append({**run, **m})
        all_results.extend(results)
        diam = [r["diameter"] for r in results if r["diameter"] is not None]
        row = [
            name, str(results[0]["nodes"]),
            "{}-{}".format(min(diam), max(diam)) if diam else "-",
            _fmt(_avg(results, "unicast_delivery"), "pct"),
            _fmt(_avg(results, "unicast_delivery_within_ttl"), "pct"),
            _fmt(_avg(results, "unicast_beyond_ttl"), "pct"),
            _fmt(_avg(results, "broadcast_reach"), "pct"),
            _fmt(_avg(results, "tx_per_unicast"), "num"),
            _fmt(_avg(results, "tx_per_broadcast"), "num"),
            _fmt(_avg(results, "airtime_per_unicast"), "sec"),
            _fmt(_avg(results, "airtime_per_broadcast"), "sec"),
            _fmt(_avg(results, "latency_p50"), "sec"),
            _fmt(_avg(results, "latency_p95"), "sec"),
            _fmt(_avg(results, "collision_rate"), "pct"),
            _fmt(_avg(results, "max_airtime_per_hour"), "num"),
        ]
        print("  ".join("{:>8}".format(c) for c in row))
        if _avg(results, "unicast_delivery_repeat") is not None:
            print("{:>8}  └ 同じ相手との 2 回目以降: 到達 {}  送信 {}  送信/最短ホップ {}（データ+ACK を最短で送れば 2.0）{}".format(
                "", _fmt(_avg(results, "unicast_delivery_repeat"), "pct"),
                _fmt(_avg(results, "tx_per_unicast_repeat"), "num"),
                _fmt(_avg(results, "tx_over_hops_repeat"), "num"),
                "  停止後の到達 " + _fmt(_avg(results, "unicast_delivery_after_failure"), "pct")
                if _avg(results, "unicast_delivery_after_failure") is not None else ""))
        if _avg(results, "unicast_delivery") is not None:
            by_tau = "  ".join("{}s {}".format(k, _fmt(_avg_tau(results, k), "pct"))
                               for k in results[0]["unicast_delivery_by_tau"])
            fault = ""
            if _avg(results, "unicast_delivery_post_fault") is not None:
                fault = "  障害前 {} / 後 {}".format(_fmt(_avg(results, "unicast_delivery_pre_fault"), "pct"),
                                                   _fmt(_avg(results, "unicast_delivery_post_fault"), "pct"))
            print("{:>8}  └ 締切つき到達 {}  重複 {}  送信/配送 {}  占有/配送 {}{}".format(
                "", by_tau, _fmt(_avg(results, "dup_app_rate"), "pct"),
                _fmt(_avg(results, "tx_per_delivered"), "num"),
                _fmt(_avg(results, "airtime_per_delivered"), "sec"), fault))
        gu = [g for r in results for g in [r["give_up_sec_p50"]] if g is not None]
        if gu or args.store_forward != "off":
            states: dict[str, int] = {}
            for r in results:
                for k, v in r["outbox_final_states"].items():
                    states[k] = states.get(k, 0) + v
            print("{:>8}  └ あきらめるまで(T_r) 中央値 {} 最大 {}（{} 回）  送り直し/ユニ {}  送り直しで届いた {}  送信箱 {}".format(
                "", _fmt(_avg(results, "give_up_sec_p50"), "sec"),
                _fmt(max((r["give_up_sec_max"] for r in results if r["give_up_sec_max"] is not None),
                         default=None), "sec"),
                sum(r["give_up_count"] for r in results),
                _fmt(_avg(results, "resend_per_unicast"), "num"),
                sum(r["delivered_after_resend"] for r in results), states or "-"))

    print()
    print("ユニ到達 = ユニキャストが宛先に届いた割合 / TTL圏内 = 宛先が TTL 以内のホップにある場合の到達率")
    print("TTL圏外 = 宛先が TTL より遠かったメッセージの割合 / ブロ到達 = ブロードキャストが届いたノードの割合")
    print("送信/ユニ・ブロ = 1 メッセージのために送られたパケット数（中継込み）/ 占有 = その電波の占有時間の合計")
    print("衝突率 = 受信判定のうち衝突で失った割合")
    print("締切つき到達 = 送ってからその秒数以内に届いた割合 / 重複 = 宛先が同じメッセージを 2 回以上受け取った分")
    print("送信/配送・占有/配送 = 届いた 1 件あたりの送信数・電波の占有時間（届かなかった分のコストも含む）")

    if args.messages_out:
        with open(args.messages_out, "w", encoding="utf-8") as f:
            for row in message_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print("保存: {}（{} メッセージ）".format(args.messages_out, len(message_rows)))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"args": vars(args), "results": all_results}, f, ensure_ascii=False, indent=2)
        print("保存: {}".format(args.json))
    return 0


if __name__ == "__main__":
    sys.exit(main())
