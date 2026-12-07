# -*- coding: utf-8 -*-
"""
sim/experiments.py  ―  シミュレーション実験の定義（JSON）を並列で回し、分析まで行う（P1-5）

    cd Raspberry/lpwa
    python3 -m sim.experiments experiments/sim/E1.json --out results/sim-precal/E1 [--jobs 4]
        [--force] [--only 条件,...] [--seed-start 51] [--seeds 50] [--no-report] [--resamples 10000]

定義（experiments/sim/build_defs.py が作る）:
    {"name": "E1", "seeds": 50, "taus": [...], "margin": 0.03, "resamples": 10000,
     "conditions": [{"condition": "E1-T2-M1-stop", "scenario": "diamond4", "router": "managed_v2",
                     "relays": [2], "faults": [...], "store_forward": "off", ...}, ...],
     "compare": [["E1-T4-M1+-stop", "E1-T4-M2-stop"], ...]}

出力（--out の下）:
    <条件>.jsonl       メッセージ単位（python3 -m sim --messages-out と同じ形式）
    <条件>.json        seed ごとの集計（Metrics.summary）
    run_manifest.json  定義の SHA-256・git のコミット・時刻・条件ごとの所要時間
    report/            python3 -m analysis.report の出力（summary.md・compare.csv・図など）

終わった条件（<条件>.json があり seed がそろっているもの）は飛ばす（--force で作り直す）。
各試行は seed だけで決まるので、並列の数を変えても結果は同じ。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
import platform
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sim.defaults import router_params as default_router_params  # noqa: E402
from sim.faults import load_faults  # noqa: E402
from sim.scenarios import SCENARIOS, run_scenario  # noqa: E402

_COND_KEYS = {"condition", "scenario", "router", "relays", "faults", "store_forward", "drain", "prekeyed",
              "messages", "mean_interval", "router_overrides", "retry_base", "retry_max", "cut_mode", "note"}


def load_definition(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    names = set()
    for c in d["conditions"]:
        unknown = set(c) - _COND_KEYS
        if unknown:
            raise ValueError("条件 {} に知らない項目: {}".format(c.get("condition"), ", ".join(sorted(unknown))))
        if c["scenario"] not in SCENARIOS:
            raise ValueError("知らないシナリオ: {}".format(c["scenario"]))
        if c["condition"] in names:
            raise ValueError("条件の名前が重複: {}".format(c["condition"]))
        names.add(c["condition"])
        load_faults(c.get("faults", []))          # 書き方の検査
    for a, b in d.get("compare", []):
        if a not in names or b not in names:
            raise ValueError("compare に定義にない条件: {}:{}".format(a, b))
    return d


def run_one(task: tuple[dict, int]) -> tuple[str, int, dict, float]:
    """1 条件・1 seed を実行する（別プロセスで呼ばれる）。"""
    cond, seed = task
    t0 = time.perf_counter()
    params = default_router_params(cond["router"])
    params.update(cond.get("router_overrides", {}))
    r = run_scenario(SCENARIOS[cond["scenario"]], cond["router"], seed, params,
                     faults=load_faults(cond.get("faults", [])), run_no=seed, with_records=True,
                     store_forward=cond.get("store_forward", "off"),
                     retry_base=cond.get("retry_base", 300.0), retry_max=cond.get("retry_max", 3600.0),
                     drain=cond.get("drain"), prekeyed=cond.get("prekeyed"), condition=cond["condition"],
                     messages=cond.get("messages"), mean_interval=cond.get("mean_interval"),
                     relays=cond.get("relays"), cut_mode=cond.get("cut_mode"))
    return cond["condition"], seed, r, time.perf_counter() - t0


def _done(out_dir: str, name: str, seeds: list[int]) -> bool:
    path = os.path.join(out_dir, name + ".json")
    if not os.path.exists(path) or not os.path.exists(os.path.join(out_dir, name + ".jsonl")):
        return False
    with open(path, encoding="utf-8") as f:
        return sorted(r["seed"] for r in json.load(f)["results"]) == seeds


def _write_condition(out_dir: str, cond: dict, results: list[dict]) -> None:
    results = sorted(results, key=lambda r: r["seed"])
    with open(os.path.join(out_dir, cond["condition"] + ".jsonl"), "w", encoding="utf-8") as f:
        for r in results:
            run = {"scenario": cond["scenario"], "router": cond["router"], "seed": r["seed"],
                   "condition": cond["condition"], "run_id": "{}-s{}".format(cond["condition"], r["seed"]),
                   "store_forward": r["store_forward"], "fault_start": r["fault_start"],
                   "duration": r["duration"], "max_airtime_per_hour": r["max_airtime_per_hour"]}
            for m in r.pop("messages"):
                f.write(json.dumps({**run, **m}, ensure_ascii=False) + "\n")
    with open(os.path.join(out_dir, cond["condition"] + ".json"), "w", encoding="utf-8") as f:
        json.dump({"condition": cond, "results": results}, f, ensure_ascii=False, indent=1)


def _sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def run_definition(def_path: str, out_dir: str, jobs: int = 1, force: bool = False,
                   only: list[str] | None = None, seed_start: int = 1, seeds: int | None = None,
                   report: bool = True, resamples: int | None = None, log=print) -> dict:
    d = load_definition(def_path)
    n_seeds = seeds or d["seeds"]
    seed_list = list(range(seed_start, seed_start + n_seeds))
    conds = [c for c in d["conditions"] if not only or c["condition"] in only]
    os.makedirs(out_dir, exist_ok=True)
    todo = [c for c in conds if force or not _done(out_dir, c["condition"], seed_list)]
    log("{}: 条件 {} 個（実行 {}・済み {}）× seed {}〜{}、{} 並列".format(
        d["name"], len(conds), len(todo), len(conds) - len(todo), seed_list[0], seed_list[-1], jobs))
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.perf_counter()
    elapsed: dict[str, float] = {}
    collected: dict[str, list[dict]] = {c["condition"]: [] for c in todo}
    by_name = {c["condition"]: c for c in todo}
    tasks = [(c, s) for c in todo for s in seed_list]
    if tasks:
        if jobs > 1:
            with mp.get_context("spawn").Pool(jobs) as pool:
                results = pool.imap_unordered(run_one, tasks, chunksize=4)
                _collect(results, collected, elapsed, by_name, out_dir, len(seed_list), log)
        else:
            _collect(map(run_one, tasks), collected, elapsed, by_name, out_dir, len(seed_list), log)
    wall = time.perf_counter() - t0
    from mesh.explog import _git_rev
    manifest = {"definition": os.path.abspath(def_path), "definition_sha256": _sha256(def_path),
                "name": d["name"], "git_rev": _git_rev(), "python": sys.version.split()[0],
                "platform": platform.platform(), "jobs": jobs, "seeds": seed_list,
                "started": started, "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
                "wall_sec": wall, "condition_cpu_sec": elapsed,
                "conditions": [c["condition"] for c in conds], "skipped": [c["condition"] for c in conds
                                                                        if c not in todo]}
    with open(os.path.join(out_dir, "run_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    log("実行 {:.0f} 秒（CPU 合計 {:.0f} 秒）".format(wall, sum(elapsed.values())))
    res = None
    if report:
        from analysis.report import run_report
        inputs = [os.path.join(out_dir, c["condition"] + ".jsonl") for c in conds]
        compares = [tuple(p) for p in d.get("compare", []) if not only or (p[0] in only and p[1] in only)]
        t1 = time.perf_counter()
        res = run_report(inputs, os.path.join(out_dir, "report"), taus=tuple(d.get("taus", (30, 120, 600, 3600))),
                         compares=compares, margin=d.get("margin", 0.03), seed=d.get("report_seed", 0),
                         resamples=resamples or d.get("resamples", 10_000), figures=True,
                         args={"definition": os.path.abspath(def_path), "seeds": seed_list})
        log("分析 {:.0f} 秒 → {}".format(time.perf_counter() - t1, os.path.join(out_dir, "report")))
    return {"manifest": manifest, "report": res}


def _collect(results, collected, elapsed, by_name, out_dir, per_cond, log) -> None:
    for name, seed, r, sec in results:
        collected[name].append(r)
        elapsed[name] = elapsed.get(name, 0.0) + sec
        if len(collected[name]) == per_cond:
            _write_condition(out_dir, by_name[name], collected[name])
            log("  {:<28} {:6.1f} 秒".format(name, elapsed[name]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m sim.experiments", description="シミュレーション実験の実行")
    ap.add_argument("definition", help="実験の定義（JSON。experiments/sim/build_defs.py が作る）")
    ap.add_argument("--out", required=True, help="出力先のフォルダ")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="並列の数（既定: CPU の数）")
    ap.add_argument("--force", action="store_true", help="終わった条件も作り直す")
    ap.add_argument("--only", help="この条件だけ（カンマ区切り）")
    ap.add_argument("--seed-start", type=int, default=1)
    ap.add_argument("--seeds", type=int, help="seed の数（既定: 定義の値）")
    ap.add_argument("--no-report", action="store_true", help="分析（analysis.report）をしない")
    ap.add_argument("--resamples", type=int, help="ブートストラップの回数（既定: 定義の値）")
    args = ap.parse_args(argv)
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    run_definition(args.definition, args.out, args.jobs, args.force, only, args.seed_start, args.seeds,
                   not args.no_report, args.resamples)
    return 0


if __name__ == "__main__":
    sys.exit(main())
