# -*- coding: utf-8 -*-
"""
analysis/  ―  実験ログの分析（docs/research/experiment_plan.md §6・§7, implementation_tasks.md P1-4）

    load.py     ログ（実機の実験用ノード・シミュレータの --event-log / --messages-out）→ 試行とメッセージ
    metrics.py  §6 の指標（試行ごと）
    stats.py    §7 の統計（試行を単位にしたブートストラップ・同等性・Holm 法・試行回数）
    report.py   CLI: python3 -m analysis.report <入力...> --out <出力先>
    figures.py  図（matplotlib があるときだけ）

読み込み・指標・統計は標準ライブラリだけで書く（Pi の上でもテストが通るように）。
"""
