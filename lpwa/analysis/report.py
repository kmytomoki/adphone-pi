# -*- coding: utf-8 -*-
"""
analysis/report.py  ―  ログ → 指標 → 条件ごとの集計と比較 → CSV・Markdown・図

    cd Raspberry/lpwa
    python3 -m analysis.report <入力...> --out results/E2 [--figures]
        [--compare M3:M4 ...] [--margin 0.03] [--taus 30,120,600,3600] [--seed 0]

入力: 1 試行のフォルダ（ノードごとの JSONL）、その親フォルダ、シミュレータの --messages-out の JSONL。
試行は "condition"（実験の設定・シミュレータの --condition）でまとめる。

出力（--out の下）:
    runs.csv         試行ごとの指標
    messages.csv     メッセージごとの記録
    summary.csv/.md  条件ごとの値と 95% 信頼区間（試行を単位にしたブートストラップ）
    compare.csv      --compare の差・比・判定（Holm 法で補正した p 値）
    manifest.json    入力ファイルの SHA-256・git のコミット・引数・乱数の種（再現のため）
    figures/*.png    --figures のとき（matplotlib が要る）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis import stats as S  # noqa: E402
from analysis.load import Run, by_condition, find_runs  # noqa: E402
from analysis.metrics import DEFAULT_BUDGET_SEC, DEFAULT_TAUS, run_metrics  # noqa: E402

FEW_RUNS = 10       # これ未満の試行数の条件には、信頼区間が狭く出がちという注意をつける


# ════════════════════════════════════════════════════════════
#  条件ごとの集計
# ════════════════════════════════════════════════════════════
def _pooled_tau(tau: str):
    def f(rows):
        n = sum(r["unicast_count"] for r in rows)
        return sum(r["_counts"]["by_tau"][tau] for r in rows) / n if n else None
    return f


def _pooled_part(part: str):
    def f(rows):
        n = sum(r["_counts"][part]["n"] for r in rows)
        return sum(r["_counts"][part]["delivered"] for r in rows) / n if n else None
    return f


def _pooled_cost(key: str):
    def f(rows):
        d = sum(r["unicast_delivered"] for r in rows)
        return sum(r["_counts"][key] for r in rows) / d if d else None
    return f


def _pooled_dup(rows):
    d = sum(r["unicast_delivered"] for r in rows)
    return sum(r["duplicates"] for r in rows) / d if d else None


def _pooled_median_latency(rows):
    lat = [x for r in rows for x in r["_latencies"]]
    return statistics.median(lat) if lat else None


STATS = {
    # 名前: (試行のリスト → 値, 説明)
    "pdr": (S.pooled("unicast_delivered", "unicast_count"), "最終到達率"),
    "pdr_pre_fault": (_pooled_part("pre_fault"), "障害の前に送ったものの到達率"),
    "pdr_post_fault": (_pooled_part("post_fault"), "障害の後に送ったものの到達率"),
    "latency_median": (_pooled_median_latency, "遅延の中央値（届いたもの）[s]"),
    "dup_app": (_pooled_dup, "アプリ層の重複（届いた 1 件あたり）"),
    "tx_per_delivered": (_pooled_cost("tx_total"), "届いた 1 件あたりの送信数"),
    "airtime_per_delivered": (_pooled_cost("airtime_total"), "届いた 1 件あたりの電波占有時間 [s]"),
    "resend_per_unicast": (S.mean_of("resend_per_unicast"), "送り直し / メッセージ"),
    "hop_retry_per_unicast": (S.mean_of("hop_retry_per_unicast"), "区間の再送 / メッセージ"),
    "max_airtime_per_hour": (S.mean_of("max_airtime_per_hour"), "ノードの最大送信時間 [s/h]"),
}


def summarize(groups: dict[str, list[dict]], taus: tuple[float, ...], seed: int, resamples: int) -> list[dict]:
    out = []
    for cond, rows in groups.items():
        row = {"condition": cond, "runs": len(rows), "messages": sum(r["unicast_count"] for r in rows),
               "warnings": sum(len(r["warnings"]) for r in rows), "few_runs": len(rows) < FEW_RUNS}
        stat_list = list(STATS.items()) + [
            ("pdr_tau_{:g}".format(t), (_pooled_tau("{:g}".format(t)), "")) for t in taus]
        for name, (fn, _) in stat_list:
            e = S.cluster_bootstrap(rows, fn, n=resamples, seed=seed)
            row[name], row[name + "_lo"], row[name + "_hi"] = e.value, e.lo, e.hi
        out.append(row)
    return out


def compare(groups: dict[str, list[dict]], pairs: list[tuple[str, str]], margin: float, seed: int,
            resamples: int) -> list[dict]:
    out = []
    for a, b in pairs:
        if a not in groups or b not in groups:
            raise SystemExit("--compare の条件がありません: {}:{}（あるもの: {}）".format(a, b, ", ".join(groups)))
        ra, rb = groups[a], groups[b]
        pdr = S.diff_bootstrap(ra, rb, STATS["pdr"][0], n=resamples, seed=seed)
        post = S.diff_bootstrap(ra, rb, STATS["pdr_post_fault"][0], n=resamples, seed=seed)
        air = S.ratio_bootstrap(ra, rb, STATS["airtime_per_delivered"][0], n=resamples, seed=seed)
        p = S.permutation_p([r["unicast_delivery"] for r in ra], [r["unicast_delivery"] for r in rb],
                            n=resamples, seed=seed)
        out.append({"a": a, "b": b, "runs_a": len(ra), "runs_b": len(rb),
                    "pdr_diff": pdr.value, "pdr_diff_lo": pdr.lo, "pdr_diff_hi": pdr.hi,
                    "pdr_equivalence": S.equivalence(pdr, margin), "margin": margin,
                    "pdr_post_fault_diff": post.value, "pdr_post_fault_diff_lo": post.lo,
                    "pdr_post_fault_diff_hi": post.hi,
                    "airtime_ratio": air.value, "airtime_ratio_lo": air.lo, "airtime_ratio_hi": air.hi,
                    "pdr_p": p})
    for row, adj in zip(out, S.holm([r["pdr_p"] for r in out])):
        row["pdr_p_holm"] = adj
    return out


# ════════════════════════════════════════════════════════════
#  出力
# ════════════════════════════════════════════════════════════
def _flat_run(m: dict) -> dict:
    row = {k: v for k, v in m.items() if not k.startswith("_") and not isinstance(v, (dict, list))}
    for t, v in m["unicast_delivery_by_tau"].items():
        row["unicast_delivery_tau_" + t] = v
    row["warnings"] = len(m["warnings"])
    row["dropped"] = sum(sum(c.values()) for c in m["dropped"].values())
    return row


def _message_rows(run: Run) -> list[dict]:
    return [{"condition": run.condition, "run_id": run.run_id, "exp_id": "-".join(map(str, m.exp_id)),
             "src": m.src, "dest": m.dest, "broadcast": m.broadcast, "t_submit": m.t_submit,
             "delivered": m.delivered, "latency": m.latency,
             "deliveries_at_dest": len(m.deliveries.get(m.dest, [])), "resends": m.resends,
             "tx": m.tx_count, "airtime": m.airtime, "hop_retries": m.hop_retries, "rtt": m.rtt,
             "sent": m.sent} for m in run.messages]


def _write_csv(path: str, rows: list[dict]) -> None:
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})


def _fmt(v, pct=False) -> str:
    if v is None:
        return "–"
    return "{:.1f}%".format(v * 100) if pct else "{:.3g}".format(v)


def _ci(row, key, pct=False) -> str:
    if row.get(key) is None:
        return "–"
    return "{} [{}, {}]".format(_fmt(row[key], pct), _fmt(row[key + "_lo"], pct), _fmt(row[key + "_hi"], pct))


def write_markdown(path: str, summary: list[dict], comps: list[dict], taus, manifest: dict) -> None:
    lines = ["# 分析結果", "",
             "- 作成: {}  ／ 入力の試行: {} ／ ブートストラップ: {} 回・乱数の種 {}".format(
                 manifest["created_at"], manifest["runs"], manifest["resamples"], manifest["seed"]),
             "- 信頼区間は試行を単位にした 95% のパーセンタイル区間。到達率は条件の中のメッセージをプールした比率",
             "- 遅延はノードの時計の差（実機で時刻同期の前は参考値）", ""]
    lines += ["| 条件 | 試行 | メッセージ | 到達率 | 障害の後の到達率 | " +
              " | ".join("{:g}s 以内".format(t) for t in taus) + " | 遅延の中央値 [s] | 送信/配送 | 占有/配送 [s] | 重複 |",
              "|" + "---|" * (9 + len(taus))]
    for r in summary:
        note = "（試行が少ない）" if r["few_runs"] else ""
        lines.append("| {}{} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["condition"], note, r["runs"], r["messages"], _ci(r, "pdr", True), _ci(r, "pdr_post_fault", True),
            " | ".join(_ci(r, "pdr_tau_{:g}".format(t), True) for t in taus),
            _ci(r, "latency_median"), _ci(r, "tx_per_delivered"), _ci(r, "airtime_per_delivered"),
            _fmt(r["dup_app"], True)))
    if comps:
        lines += ["", "## 比較（b − a、比は b / a）", "",
                  "| a | b | 到達率の差 | 判定（許容幅 ±{:g}） | 障害の後の到達率の差 | 占有/配送の比 | p（Holm） |".format(
                      comps[0]["margin"]),
                  "|---|---|---|---|---|---|---|"]
        for c in comps:
            lines.append("| {} | {} | {} [{}, {}] | {} | {} | {} [{}, {}] | {} |".format(
                c["a"], c["b"], _fmt(c["pdr_diff"], True), _fmt(c["pdr_diff_lo"], True),
                _fmt(c["pdr_diff_hi"], True), c["pdr_equivalence"],
                "–" if c["pdr_post_fault_diff"] is None else "{} [{}, {}]".format(
                    _fmt(c["pdr_post_fault_diff"], True), _fmt(c["pdr_post_fault_diff_lo"], True),
                    _fmt(c["pdr_post_fault_diff_hi"], True)),
                _fmt(c["airtime_ratio"]), _fmt(c["airtime_ratio_lo"]), _fmt(c["airtime_ratio_hi"]),
                _fmt(c["pdr_p_holm"])))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_manifest(runs: list[Run], args: dict, seed: int, resamples: int) -> dict:
    files = set()
    for r in runs:
        if os.path.isdir(r.path):
            files |= {os.path.join(r.path, n) for n in os.listdir(r.path) if n.endswith(".jsonl")}
        elif r.path:
            files.add(r.path)
    from mesh.explog import _git_rev
    return {"created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "git_rev": _git_rev(),
            "python": sys.version.split()[0], "args": args, "seed": seed, "resamples": resamples,
            "runs": len(runs), "inputs": {os.path.abspath(p): _sha256(p) for p in sorted(files)}}


def run_report(paths: list[str], out_dir: str, taus=DEFAULT_TAUS, compares=(), margin: float = 0.03,
               seed: int = 0, resamples: int = S.DEFAULT_RESAMPLES, budget: float = DEFAULT_BUDGET_SEC,
               figures: bool = False, fault_start: float | None = None, args: dict | None = None) -> dict:
    runs = find_runs(paths)
    if fault_start is not None:
        for r in runs:
            r.fault_start = (r.base or 0.0) + fault_start
    metrics = [run_metrics(r, taus, budget) for r in runs]
    groups: dict[str, list[dict]] = {}
    for m in metrics:
        groups.setdefault(m["condition"], []).append(m)
    groups = dict(sorted(groups.items()))
    summary = summarize(groups, taus, seed, resamples)
    comps = compare(groups, list(compares), margin, seed, resamples) if compares else []
    os.makedirs(out_dir, exist_ok=True)
    manifest = build_manifest(runs, args or {}, seed, resamples)
    _write_csv(os.path.join(out_dir, "runs.csv"), [_flat_run(m) for m in metrics])
    _write_csv(os.path.join(out_dir, "messages.csv"), [row for r in runs for row in _message_rows(r)])
    _write_csv(os.path.join(out_dir, "summary.csv"), summary)
    if comps:
        _write_csv(os.path.join(out_dir, "compare.csv"), comps)
    write_markdown(os.path.join(out_dir, "summary.md"), summary, comps, taus, manifest)
    made = []
    if figures:
        from analysis import figures as F
        made = F.make_all(os.path.join(out_dir, "figures"), summary, groups, taus, budget)
    manifest["figures"] = made
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    return {"runs": runs, "metrics": metrics, "summary": summary, "compare": comps, "manifest": manifest}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m analysis.report", description="ADREN 実験ログの分析")
    ap.add_argument("inputs", nargs="+", help="試行のフォルダ・その親・--messages-out の JSONL")
    ap.add_argument("--out", required=True, help="出力先のフォルダ")
    ap.add_argument("--taus", default=",".join("{:g}".format(t) for t in DEFAULT_TAUS),
                    help="締切つき到達率の締切（秒, カンマ区切り）")
    ap.add_argument("--compare", action="append", default=[], metavar="A:B",
                    help="条件 A と B を比べる（b − a）。複数可")
    ap.add_argument("--margin", type=float, default=0.03, help="同等とみなす到達率の差の許容幅（既定 0.03）")
    ap.add_argument("--seed", type=int, default=0, help="ブートストラップの乱数の種")
    ap.add_argument("--resamples", type=int, default=S.DEFAULT_RESAMPLES)
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_SEC, help="送信予算 [s/h]（仮の値 360）")
    ap.add_argument("--fault-start", type=float,
                    help="障害の開始（送信開始からの秒）。ログに障害の時刻がないときに指定する")
    ap.add_argument("--figures", action="store_true", help="図も作る（matplotlib が要る）")
    args = ap.parse_args(argv)
    taus = tuple(float(x) for x in args.taus.split(",") if x.strip())
    pairs = []
    for c in args.compare:
        a, sep, b = c.partition(":")
        if not sep or not a or not b:
            ap.error("--compare は A:B の形: {}".format(c))
        pairs.append((a, b))
    res = run_report(args.inputs, args.out, taus, pairs, args.margin, args.seed, args.resamples,
                     args.budget, args.figures, args.fault_start, args=vars(args))
    print("試行 {} 件・条件 {} 個 → {}".format(len(res["runs"]), len(res["summary"]), os.path.abspath(args.out)))
    for r in res["summary"]:
        print("  {:<28} 試行 {:3d}  到達率 {}".format(r["condition"], r["runs"], _ci(r, "pdr", True)))
    warns = sum(len(m["warnings"]) for m in res["metrics"])
    if warns:
        print("  警告 {} 件（runs.csv の warnings 列）".format(warns))
    return 0


if __name__ == "__main__":
    sys.exit(main())
