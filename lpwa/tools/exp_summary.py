#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/exp_summary.py  ―  1 試行分の実験ログ（mesh/explog.py の JSONL）の簡単な集計

**暫定**。P1-4（lpwa/analysis/）で置き換える。予備機で M0〜M4 の到達率を確かめるためのもの。

    python3 tools/exp_summary.py ~/explog/T1-M2-r01          # 表で表示
    python3 tools/exp_summary.py ~/explog/T1-M2-r01 --json   # JSON で表示

到達率は「送信元が出した（submit）メッセージのうち、宛先が受け取った（deliver）割合」を実験 ID で
数える。再起動で送らなかった分（skipped）は分母に入れない。遅延はノードの時計の差なので、
時刻同期（P1-3）の前は参考値。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys
from collections import Counter, defaultdict


def _read(path: str) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"event": "_broken", "line": n})   # 電源断で途中まで書かれた行など
    return out


def _seq_gaps(lines: list[dict]) -> list[str]:
    """header ごとに seq が 0 から欠けずに続いているか。"""
    gaps, expect = [], None
    for ln in lines:
        if ln.get("event") == "_broken":
            gaps.append("壊れた行（{} 行目）".format(ln["line"]))
            continue
        if ln.get("event") == "header":
            expect = 0
        if expect is not None and ln.get("seq") != expect:
            gaps.append("seq が {} のはずが {}".format(expect, ln.get("seq")))
            expect = ln.get("seq")
        if expect is not None:
            expect += 1
    return gaps


def summarize(run_dir: str) -> dict:
    files = sorted(glob.glob(os.path.join(run_dir, "*.jsonl")))
    if not files:
        raise SystemExit("ログが見つかりません: {}".format(run_dir))
    submits: dict[tuple, dict] = {}
    resends: Counter = Counter()
    delivers: dict[tuple, list[float]] = defaultdict(list)
    skipped: dict[int, list[int]] = {}
    ready: dict[int, dict] = {}
    tx_by_kind: Counter = Counter()
    dropped: dict[int, Counter] = defaultdict(Counter)
    leaks: Counter = Counter()
    warnings: list[str] = []
    method = None
    for path in files:
        lines = _read(path)
        node = next((ln.get("node") for ln in lines if "node" in ln), None)
        for g in _seq_gaps(lines):
            warnings.append("ノード {}: {}".format(node, g))
        allowed = None
        for ln in lines:
            ev = ln.get("event")
            if ev == "header":
                method = method or ln.get("method")
                links = ((ln.get("exp_config") or {}).get("topology") or {}).get("links")
                allowed = None if links is None else {frozenset(l) for l in links}
            elif ev == "rx" and ln.get("dropped"):
                dropped[node][ln.get("cut")] += 1
            elif ev == "rx" and allowed is not None and ln.get("last_hop") not in (None, node) \
                    and frozenset((ln["last_hop"], node)) not in allowed:
                leaks[node] += 1          # 遮断したはずのリンクから捨てられずに通った
            elif ev == "submit" and ln.get("exp_id"):
                exp = tuple(ln["exp_id"])
                if ln.get("resend"):
                    resends[exp] += 1
                else:
                    submits.setdefault(exp, {"t": ln["t_wall"], "src": ln["node"], "dest": ln["dest"],
                                             "sent": ln.get("key_msg_id") is not None})
            elif ev == "deliver" and ln.get("exp_id") and ln.get("dest") == ln.get("node"):
                delivers[tuple(ln["exp_id"])].append(ln["t_wall"])
            elif ev == "skipped":
                skipped[ln["node"]] = ln["seqs"]
            elif ev == "ready":
                ready[ln["node"]] = {"complete": ln["complete"], "missing": ln["missing"]}
                if not ln["complete"]:
                    warnings.append("ノード {}: 送信開始の時点で ANNOUNCE が届いていない相手 {}".format(
                        ln["node"], ln["missing"]))
            elif ev == "tx":
                tx_by_kind[ln.get("kind")] += 1

    flows: dict[str, dict] = {}
    by_flow: dict[tuple[int, int], list[tuple]] = defaultdict(list)
    for exp, s in submits.items():
        by_flow[(s["src"], s["dest"])].append(exp)
    for (src, dest), exps in sorted(by_flow.items()):
        lat = sorted(min(delivers[e]) - submits[e]["t"] for e in exps if delivers.get(e))
        got = sum(1 for e in exps if delivers.get(e))
        flows["{}->{}".format(src, dest)] = {
            "submitted": len(exps),
            "delivered": got,
            "pdr": got / len(exps),
            "duplicates": sum(len(delivers[e]) - 1 for e in exps if delivers.get(e)),
            "resends": sum(resends[e] for e in exps),
            "latency_p50": statistics.median(lat) if lat else None,
            "latency_max": lat[-1] if lat else None,
            "not_sent": sum(1 for e in exps if not submits[e]["sent"] and not resends[e]),
        }
    for node, n in sorted(leaks.items()):
        warnings.append("ノード {}: topology.links にないリンクから {} 件のパケットが捨てられずに通った".format(node, n))
    return {"run_dir": run_dir, "method": method, "nodes": len(files), "flows": flows,
            "skipped": skipped, "ready": ready, "tx_by_kind": dict(tx_by_kind),
            "dropped": {str(n): dict(c) for n, c in sorted(dropped.items())}, "warnings": warnings,
            "note": "遅延はノードの時計の差（時刻同期の前は参考値）"}


def _print(s: dict) -> None:
    print("{}  方式={}  ノード {} 台".format(s["run_dir"], s["method"], s["nodes"]))
    for name, f in s["flows"].items():
        lat = "-" if f["latency_p50"] is None else "{:.2f}s / {:.2f}s".format(f["latency_p50"], f["latency_max"])
        print("  {:>9}  到達 {:3d}/{:3d}（{:5.1f}%）  重複 {}  送り直し {}  遅延 中央値/最大 {}".format(
            name, f["delivered"], f["submitted"], f["pdr"] * 100, f["duplicates"], f["resends"], lat))
    print("  送信の種類別: {}".format(s["tx_by_kind"]))
    for node, c in s["dropped"].items():
        print("  ノード {} が論理的な遮断で捨てた: {}".format(node, c))
    for node, seqs in s["skipped"].items():
        print("  ノード {} は再起動で {} 件を送らなかった: {}".format(node, len(seqs), seqs))
    for w in s["warnings"]:
        print("  警告: {}".format(w))
    print("  （{}）".format(s["note"]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools/exp_summary.py", description="実験ログ 1 試行分の簡単な集計（暫定）")
    ap.add_argument("run_dir")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    s = summarize(args.run_dir)
    if args.json:
        print(json.dumps(s, ensure_ascii=False, indent=1))
    else:
        _print(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
