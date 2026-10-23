#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/exp_summary.py  ―  1 試行分の実験ログ（mesh/explog.py の JSONL）を流れごとに表示する

予備機でその場で確かめるための短い表示。読み込みと指標は analysis/（P1-4）と同じ。
複数の試行・条件の比較や信頼区間・図は python3 -m analysis.report を使う。

    python3 tools/exp_summary.py ~/explog/T1-M2-r01          # 表で表示
    python3 tools/exp_summary.py ~/explog/T1-M2-r01 --json   # JSON で表示

到達率は「送信元が出した（submit）メッセージのうち、宛先が受け取った（deliver）割合」を実験 ID で
数える。再起動で送らなかった分（skipped）は分母に入れない。遅延はノードの時計の差なので、
時刻同期（P1-3）の前は参考値。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis.load import load_run  # noqa: E402
from analysis.metrics import flow_table  # noqa: E402


def summarize(run_dir: str) -> dict:
    if not os.path.isdir(run_dir):
        raise SystemExit("ログが見つかりません: {}".format(run_dir))
    try:
        run = load_run(run_dir)
    except FileNotFoundError as e:
        raise SystemExit(str(e))
    return {"run_dir": run_dir, "method": run.header.get("method"), "condition": run.condition,
            "nodes": len(run.nodes), "flows": flow_table(run), "skipped": run.skipped,
            "ready": run.ready, "tx_by_kind": dict(run.tx_by_kind),
            "dropped": {str(n): dict(c) for n, c in sorted(run.dropped.items())},
            "warnings": list(run.warnings),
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
    ap = argparse.ArgumentParser(prog="tools/exp_summary.py", description="実験ログ 1 試行分の簡単な表示")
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
