# 実装タスク（卒業研究）

- 作成: 2026-10-23（Phase 5 の成果物）／状態: **P0-1・P0-2・P0-3・P1-4・P1-8 完了、P1-5 は校正前の実行まで完了、P0-4・P1-1 は実装済みで予備機での確認待ち（2026-10-23）。他は未着手**（§0）
- 優先度: **P0** 研究を成立させるために必須 ／ **P1** 主仮説（H1・H2）の検証に必要 ／ **P2** 時間があれば行う発展課題
- パスは `Raspberry/` からの相対パス。見積もりは 1 人・実働日

> **変更の原則**
> - 既存のルーター（`mesh/router.py`・`mesh/reliable.py`）の**判断ロジックは変えない**。比べる対象そのものを変えると、これまでのシミュレーション結果（`ROUTING_PLAN.md`）と比べられなくなるため。変えるのは P2-3 のように評価のあとに意図して変えるものだけ
> - 計測用の追加は**既定で無効**にし、無効のときは今と同じ動作・出力にする（テストで確かめる）
> - **11 月の実証機（10 台）には、実証が終わるまで計測用の変更を入れない**（`docs/hardware/productization/test_plan.md` のルール）。入れるかどうかはユーザーが決める
> - 既存のユニットテストを毎回すべて通す（P0-1 の後で 111 件）

---

## 0. 進捗

| ID | 状態 | ブランチ（`Raspberry/`） | メモ |
|---|---|---|---|
| P0-1 | 完了 2026-10-23 | `feature/research-sim-faults` | 新規 `lpwa/sim/faults.py`、`Medium` のマスク・途絶（`cut_mode` = blackout / filter）、`SimNode` の世代番号つき停止・再起動、`Metrics` の締切つき到達率・アプリ層の重複・配送 1 件あたりのコスト・障害の前後、実験 ID（本文の先頭 10 バイト）、`line3`/`diamond4`/`ladder6`、CLI の `--faults`/`--cut-mode`/`--taus`/`--role`/`--default-role`/`--messages-out`。テスト `lpwa/tests/test_sim_faults.py`（20 件）とゴールデン値 `lpwa/tests/fixtures/sim_golden.json`（障害なしで変更前と一致することを確認）。`mesh/` は無変更 |
| P0-2 | 完了 2026-10-23 | 同上 | 新規 `lpwa/sim/gateway_harness.py`（各ノードに `MeshGateway` + `Store(":memory:")`。入力は BLE v2 の MSG フレームを `on_ble_write` へ。`_RouterTap` で送り直しを実験 ID に結びつける。Store は再起動をまたいで残し、再起動後は `MeshGateway` を作り直して `start()`）、engine の `deliver_hooks` / `restart_hooks`、`run_scenario(store_forward="off"/"noretry"/"on", retry_base, retry_max, hold_sec, drain)`、指標 `give_up_*`（T_r）・`resend_per_unicast`・`delivered_after_resend`・`outbox_final_states`・`inbox_unicast_rows`、CLI の `--store-forward`/`--retry-base`/`--retry-max`/`--hold-sec`/`--drain`。テスト 8 件追加（計 28 件、全体 119 件）。`mesh/`・`gateway.py`・`store.py` は無変更。T_r の結果は [experiment_plan.md](experiment_plan.md) §2.1 |
| — | 確認（P0-2 で再現） | 同上 | 監査で予想した「ACK だけが失われると送り直しがアプリ層の重複になる」（[system_audit.md](system_audit.md) §1.3-1）を、`line3` で送信元–中継のリンクを ACK の戻りの時間だけ切って再現した（`test_lost_ack_makes_app_level_duplicate`）。受信箱の件数とルーターがアプリ層へ渡した回数は一致する |
| — | 既存の不安定なテスト（P0-2 で発見、未修正） | — | `tests/test_bridge_v2.py` `test_ble_roundtrip_over_mesh` が、PC の負荷が高いと失敗する（2026-10-23、単独で 8 回中 3 回。**変更前の HEAD でも同じ 3/8**）。ブロードキャストの配送状態の通知（20ms 間隔で書き出す）が出る前に `statuses(101)[0]` を確かめているため。シミュレータの変更とは無関係。直すなら待ち条件に配送状態を加える |
| — | 発見（P0-2） | — | シミュレーションの `diamond4` で、ウォームアップ 120 秒のあいだに送信元が宛先の鍵を受け取れない seed が 50 中 8 あった。「鍵交換済み」という統制条件を満たすため P1-8 を追加 |
| P0-3 | 完了 2026-10-23（実機での確認は P0-4） | 同上 | 新規 `lpwa/mesh/explog.py`（`ExpLog`・`LoggingStore`・実験 ID の形式。`sim/metrics.py` の実験 ID はここから読む）、`mesh/realtime.py` に `explog` 引数とフック 3 か所、`mesh_node.py`・`ble_final_version/adphone_ble_lpwa_bridge.py` は `ADREN_EXPLOG_DIR` があるときだけ有効（ブリッジは `LoggingStore` も）、シミュレータの `--event-log DIR`（`run_scenario(event_log_dir=...)`）。テスト `lpwa/tests/test_explog.py` 12 件（全体 135 件）。ルーターの判断ロジックは無変更。ログ仕様の変更点は [experiment_plan.md](experiment_plan.md) §5.4 の末尾。**実証機には入れていない**（環境変数を設定しなければ無効） |
| P0-4 | 実装済み 2026-10-23（**予備機での確認は未実施**） | 同上 | 新規 `lpwa/tools/exp_common.py`（実験の設定・方式の対応・送信スケジュール・BLE v2 のフレーム・送信時間の見積もり）、`lpwa/tools/exp_node.py`（`ExperimentNode`。ブリッジが動いていたら起動を拒否、送信予算の 50% を超える設定で警告、`--dry-run`、再起動で過ぎた時刻の分は送らず送信箱は開き直す、ANNOUNCE がそろったかを `ready` に記録）、`lpwa/tools/exp_summary.py`（暫定の集計）、`lpwa/experiments/`（手順と例）。`mesh/explog.py` に `note()` と `submit(resend=...)` を追加。テスト `lpwa/tests/test_exp_node.py` 16 件（偽の無線で直線 3 台・ダイヤモンド 4 台、M0〜M4、途絶、再起動）。`mesh/` のルーター・`gateway.py`・ブリッジは無変更。残り: 予備機で [lpwa/experiments/README.md](../../lpwa/experiments/README.md) §4 の 3 項目 |
| P1-1 | 実装済み 2026-10-23（**机上の予備機での確認は未実施**） | 同上 | 新規 `lpwa/mesh/linkfilter.py`（`packet_sender`・`FilteredPort`）。実験の設定に `topology`（`links`・`outages`・`seed`）を追加し、途絶の時刻表は `sim/faults.compile_faults` で作る（`tools/exp_common.compile_topology`）。`exp_node.py` は `topology` があるときだけ無線を `FilteredPort` で包み、`topology`（隣・自分の途絶区間）と終了時の `filter`（捨てた数）を記録。`exp_summary.py` に捨てた数と「遮断したリンクから通った」の警告。`mesh/explog.py` の `rx` は捨てたパケットを「見た」扱いにせず `cut` を残す。テスト `lpwa/tests/test_linkfilter.py` 8 件と `test_exp_node.py` 6 件（全体 165 件）。ルーター・ブリッジ・`mesh_node.py` は無変更。残り: [lpwa/experiments/README.md](../../lpwa/experiments/README.md) §4 の机上 3 台の確認 |
| P1-4 | 完了 2026-10-23 | 同上 | 新規 `lpwa/analysis/`（`load.py`・`metrics.py`・`stats.py`・`report.py`・`figures.py`）。読み込み・指標・統計は標準ライブラリだけ、図は matplotlib。シミュレータは `--event-log` のときも `submit` を書き、`--condition` と障害の時刻（`faults`）を記録。実験の設定にも `condition`。`tools/exp_summary.py` は `analysis` を使う形に置き換え。テスト `lpwa/tests/test_analysis.py` 15 件（全体 180 件）: 手計算との一致、**シミュレータの集計との一致（イベントログ・`--messages-out` の両方、送信箱・途絶・鍵の事前配布を含む）**、実機の形式、統計の既知の値、レポート。図は表示を目で確かめた（凡例と文字の重なりを直した） |
| P1-5 | 校正前の実行を完了 2026-10-23（校正後の再実行は P0-5 の後） | 同上 | 新規 `lpwa/sim/experiments.py`（定義を並列で回し analysis まで）・`lpwa/sim/defaults.py`・`lpwa/experiments/sim/build_defs.py` と定義 `E1.json`（30 条件）・`E2.json`（32）・`E3.json`（24）。`run_scenario` に `messages` / `mean_interval` の上書きと `relays`（リスト / `k_min` / `k_plus`）。定義は実行の前にコミット（`24f21b3`）。各 50 seed、計 4,300 試行（4 並列で約 12 分、分析約 13 分）。**結果: [results_sim.md](results_sim.md)**。H1 は事前の基準では不支持だが、M1・M1+（ROUTER）と M2（CLIENT）の中継のふるまいが違う交絡があり無効 → E1b を提案。H2 はおおむね支持。H3 は T4 で不支持。テスト `lpwa/tests/test_sim_experiments.py` 8 件（全体 188 件） |
| P1-8 | 完了 2026-10-23 | 同上 | `run_scenario(prekeyed=...)`・`Scenario.prekeyed`・CLI `--prekeyed/--no-prekeyed`。鍵はルーターが自分で作るのと同じ引き方で作り（鍵の値も乱数の並びも変わらない）、全ルーターを作った後に全員の NodeDB へ `learn()` で登録。`line3`/`diamond4`/`ladder6` は既定で有効、既存シナリオは無効。`diamond4` の 50 seed すべてで鍵待ち 0・TOFU の不一致 0。テスト 4 件追加（全体 123 件）。T_r を測り直した（[experiment_plan.md](experiment_plan.md) §2.1。中央値は変わらず） |
| — | 修正（P0-1 の途中で発見） | 同上 | 既存の `--routers N`（ROUTER 役の指定）が `routed_v2` では黙って無視されていた（`ReliableRouter` が `roles` を `**kw` で受けるため、シグネチャの判定をすり抜けていた）。`scenarios._accepts` で親クラスまでたどるように直した。`ROUTING_PLAN.md` の結果は `managed_v2` でしか `--routers` を使っていないので影響しない |

---

## 1. タスク一覧

| ID | 優先度 | タスク | 変更・追加するファイル | 依存 | 完了条件 | 見積もり |
|---|---|---|---|---|---|---|
| P0-0 | P0 | 先行研究の本文の入手と読み込み（BPoL・Humanity Lifeline・LOCATE 雑誌版・R-AODV・国内文献）、ARIB STD-T108 の確認 | `docs/research/related_work.md` | — | 4 件の確認レベルが「本文」になり、ギャップ G1・G2 の判定を更新。送信時間の上限の根拠（条文・表の番号）を記録 | 読む作業 2 日（入手待ちは別） |
| P0-1 | P0 | シミュレータの障害モデルと指標の追加: リンク途絶の時間窓・ランダムな断続、ノードの再起動、締切つき到達率、実験 ID によるアプリ層の重複、配送 1 件あたりの送信数・占有時間、JSONL 出力（任意） | `lpwa/sim/radio.py`（`Medium.receptions` に途絶の判定、理由 `outage`）、`lpwa/sim/engine.py`（`SimNode.revive`）、`lpwa/sim/metrics.py`、`lpwa/sim/scenarios.py`（`Scenario` に障害の指定）、新規 `lpwa/sim/faults.py`、`lpwa/tests/test_sim.py` | — | (1) 途絶中のリンクは受信できず、途絶後は戻るテスト (2) 再起動したノードが新しい `boot_id` で参加するテスト (3) **障害を指定しないとき、既存シナリオの集計が seed ごとに今と完全に一致する**（回帰テスト） (4) 既存テストがすべて通る | 3〜4 日 |
| P0-2 | P0 | シミュレータに送信箱（`MeshGateway` + `Store(":memory:")`）を載せ、M4 を評価できるようにする。ルーターがあきらめるまでの時間 T_r を測る | 新規 `lpwa/sim/gateway_harness.py`、`lpwa/sim/scenarios.py`（`store_forward` オプション）、`lpwa/tests/test_sim.py` | P0-1 | (1) T_r より長い途絶のあとで、送信箱の送り直しで届くテスト (2) `MeshGateway` のコードは無変更（時計 `wall` に仮想時刻を渡すだけ） (3) T2・T4 で T_r の分布（中央値・最大）を出力 | 2 日 |
| P0-3 | P0 | 実機の構造化ログ（JSONL, [experiment_plan.md](experiment_plan.md) §5） | 新規 `lpwa/mesh/explog.py`、`lpwa/mesh/realtime.py`（`transmit`・`poll`・`deliver` にフック）、`lpwa/tests/test_explog.py` | — | (1) 環境変数 `ADREN_EXPLOG_DIR` がないときは何も書かず、既存の動作・ログが変わらない (2) 偽の `RadioPort` で送受信したとき、§5.4 の項目がそろう (3) 1 時間の連続動作でログの欠番がない（`seq`） | 2 日 |
| P0-4 | P0 | 実験用ノード（BLE なし）: 設定ファイルを読み、M1・M1+・M2〜M4 のどれかで起動し、送信スケジュールに沿って実験 ID 入りの本文を送る。M4 は `MeshGateway` を BLE なしで使う | 新規 `lpwa/tools/exp_node.py`、`lpwa/experiments/README.md`（設定の書き方） | P0-3 | 予備の 2 台（実証機以外）で、M1〜M4 のそれぞれ 20 メッセージを送り、P1-4 のスクリプトで到達率が出せる | 2〜3 日 |
| P0-5 | P0 | 校正実験 E0 と、`RadioParams` を合わせるスクリプト | 新規 `lpwa/analysis/calibrate.py`、`docs/research/` に結果の記録 | P0-3, P0-4, P0-6 | 4〜6 距離 × 200 パケット × 2 日のデータから、`path_loss_exponent`・`pl0_db`・`shadowing_sigma_db`・`fading_sigma_db`・`packet_error_rate` と、その信頼区間を出す | スクリプト 1 日 + 屋外 2 日 |
| P0-6 | P0 | 実験に使う全台の記録（写真・E220 の実装形態・アンテナ型番・`setting.ini`・OS・コミット） | `docs/research/hardware_inventory.md`（新規） | — | 使う台数分の記録がそろい、無線設定が全台で同じことを確認 | 0.5 日 |
| P1-1 | P1 | 論理的なリンク遮断（受信フィルタ）: トポロジ表と途絶の時刻表に従って、指定したリンクの受信を両端で捨てる | 新規 `lpwa/mesh/linkfilter.py`（`RadioPort` を包む `FilteredPort`）、`lpwa/tools/exp_node.py`、`lpwa/tests/test_linkfilter.py` | P0-4 | (1) 机上の 3 台で T1（S と D が互いに聞こえない）が成り立つ (2) 時刻表どおりに遮断・復帰し、`rx.dropped` が記録される (3) フィルタを使わないとき動作が変わらない | 1.5 日 |
| P1-2 | P1 | 実験の自動化（記録用 PC から SSH で設定配布・起動・障害の注入・停止・ログ回収・SHA-256） | 新規 `lpwa/tools/exp_orchestrator.py`、`lpwa/experiments/E1/config.json` など | P0-4, P1-1 | 1 コマンドで、方式の順序を入れ替えながら N 試行を無人で回せる。中止条件（[experiment_plan.md](experiment_plan.md) §4.4）を検出して記録する | 3 日 |
| P1-3 | P1 | 時刻同期の手順（chrony）とオフセットの記録 | `docs/research/time_sync.md`（新規）、`lpwa/tools/exp_orchestrator.py` | P1-2 | 試行の前後にオフセットがログに残る。10ms 以内を確認できる | 0.5 日 |
| P1-4 | P1 | 分析スクリプト（JSONL → メッセージ単位の表 → 指標 → クラスタ・ブートストラップ → 図表） | 新規 `lpwa/analysis/`（`load.py`・`metrics.py`・`stats.py`・`report.py`）、`lpwa/tests/test_analysis.py` | P0-1（シミュレーションの JSONL）, P0-3 | (1) 手で作った小さなログで、各指標が手計算と一致する (2) シミュレーションと実機のログを同じコマンドで処理できる (3) [experiment_plan.md](experiment_plan.md) §7.4 の図表が出る | 3〜4 日 |
| P1-5 | P1 | シミュレーション実験 E1〜E3（校正前 → 校正後）の実行と整理 | `lpwa/experiments/E1..E3/`、`docs/research/results_sim.md`（新規） | P0-1, P0-2, P1-4（校正後は P0-5） | 各条件 50 seed。校正前・後の両方の結果を表にする | 3 日 |
| P1-6 | P1 | 実機実験: E1（T1・T2）、E2（代表 2 条件）、E3（2 水準） | `lpwa/experiments/`、生ログ（リポジトリ外）と SHA-256 一覧 | P0-4〜P0-6, P1-1〜P1-3 | 予備実験 → 試行回数の決定と記録（§7.3）→ 本番。中止した試行も理由つきで残る | 屋内外で 6〜8 日 |
| P1-7 | P1 | シミュレーションと実機の一致の検証（E4） | `docs/research/results_validation.md`（新規） | P1-5, P1-6 | T1・T2 の代表条件の比較表と、外れた場合の原因の検討 | 1 日 |
| P1-8 | P1 | シミュレーションで鍵を事前に配る（全ノードの NodeDB に互いの鍵を入れてから始める）オプション。実機の「鍵交換済み」と条件をそろえる | `lpwa/sim/scenarios.py`（`run_scenario(prekeyed=True)` で `identity` と `NodeDB` を前もって作って渡す） | P0-2 | (1) `diamond4` の 50 seed すべてで鍵待ち（`key_wait`）が 0 (2) 既定（無効）ではゴールデン値と一致 | 0.5 日 |
| P2-1 | P2 | M5: リンクの回復を契機にした送り直し（宛先方向のノードの電波を聞いたら送信箱の次回時刻を前倒し） | `lpwa/mesh/gateway.py`（`on_event` に契機を追加）、`lpwa/mesh/reliable.py`（隣ノードを聞いたときのイベントを出すだけ）、テスト | P0-2 | 既定は無効。シミュレーションで M4 と比べ、遅延と送信数の変化を出す | 2 日 + 評価 1 日 |
| P2-2 | P2 | 中継ノードでの蓄積（カストディ転送） | `lpwa/mesh/reliable.py` ほか（大きな変更） | P0-2 | — | 1〜2 週（**卒業研究の期間内では推奨しない**） |
| P2-3 | P2 | 送り直しでの重複への対策（送り直しでもメッシュの `msg_id` を保つ、または宛先でアプリ層の ID による重複排除） | `lpwa/mesh/gateway.py`、`lpwa/mesh/store.py`、場合により `mesh/bleproto.py` | E2 の結果 | 対策の前後で DupApp を比べる。BLE プロトコルやパケット形式を変える場合はアプリ側（`lib/bleProtocol.ts`）と同時に変える | 1〜2 日 |
| P2-4 | P2 | 方式ごとの消費電力（USB 電力計） | `docs/research/` | P1-6 | 試行ごとの平均電力の記録 | 1 日 |
| P2-5 | P2 | SF・出力を変えた条件（SF9 など） | `setting.ini`、シミュレーションの引数 | P1-5 | 送信時間の制約内でのみ | 1〜2 日 |

### 依存関係

```mermaid
flowchart LR
  P00[P0-0 文献の本文]
  P01[P0-1 sim 障害・指標] --> P02[P0-2 sim 送信箱 / T_r]
  P03[P0-3 実機ログ] --> P04[P0-4 実験用ノード]
  P06[P0-6 機材の記録] --> P05[P0-5 校正 E0]
  P04 --> P05
  P04 --> P11[P1-1 論理遮断] --> P12[P1-2 自動化] --> P13[P1-3 時刻同期]
  P01 --> P14[P1-4 分析]
  P03 --> P14
  P02 --> P15[P1-5 sim 実験]
  P14 --> P15
  P05 --> P15
  P12 --> P16[P1-6 実機実験]
  P13 --> P16
  P05 --> P16
  P15 --> P17[P1-7 一致の検証]
  P16 --> P17
  P02 --> P21[P2-1 回復契機]
  P16 --> P23[P2-3 重複対策]
```

---

## 2. 成果物との対応

| # | 成果物 | ファイル | 状態 |
|---|---|---|---|
| 1 | 既存実装の構成図と監査結果 | [system_audit.md](system_audit.md) | 作成済み（2026-10-23） |
| 2 | 先行研究比較表 | [related_work.md](related_work.md) | 作成済み。P0-0 で更新 |
| 3 | 研究課題・仮説・変数の定義 | [research_plan.md](research_plan.md) §3–4、[experiment_plan.md](experiment_plan.md) §2 | 作成済み（第一候補） |
| 4 | 実験条件一覧 | [experiment_plan.md](experiment_plan.md) §3 | 作成済み |
| 5 | ログ仕様 | [experiment_plan.md](experiment_plan.md) §5 | 作成済み。P0-3 で実装 |
| 6 | 実験コード・設定 | `lpwa/sim/`・`lpwa/tools/exp_*.py`・`lpwa/experiments/` | P0-1〜P1-2 |
| 7 | データ分析スクリプト | `lpwa/analysis/` | P1-4 |
| 8 | グラフ・統計結果 | `docs/research/results_*.md`、`figs/` | P1-5〜P1-7 |
| 9 | 再現手順 | [experiment_plan.md](experiment_plan.md) §10、`lpwa/experiments/README.md` | 骨子のみ。実装後に確定 |
| 10 | 卒業論文の章立てと執筆方針 | [research_plan.md](research_plan.md) §11 | 作成済み（案） |

---

## 3. 日程（案）

卒業論文の提出日が分からないため、**2027 年 1 月末に本文の初稿**を置いた仮の日程。11 月は実証（11/20 沖縄、11/27–28 徳島）と準備を優先する（`test_plan.md` の第 5〜6 週と重なる）。

| 期間 | 主な作業 |
|---|---|
| 10/24〜11/2 | P0-0（本文の入手依頼）、P0-1、P0-6、research_plan の指導教員との確認 |
| 11/3〜11/19 | P0-2、P0-3、P0-4（**実証機以外の予備機で**）、P1-4 の骨格、シミュレーションの予備実行（校正前） |
| 11/20、11/27〜28 | 実証。研究のための操作はしない。既存のログ（journal）を受動的に保存し、実際に起きた欠損・遅延の記録として使えるか後で確認する |
| 12/1〜12/20 | P0-5（E0 校正）、P1-1〜P1-3、実機 E1 の予備 → 本番 |
| 12/21〜1/10 | 実機 E2・E3、P1-5（校正後）、P1-7 |
| 1/11〜1/31 | 分析の仕上げ、本文の執筆 |
| 2 月 | 指導教員の確認・修正、発表準備。時間があれば P2-1 |

---

## 4. リスク

| リスク | 影響 | 対策 |
|---|---|---|
| 11 月の実証の準備・対応に時間を取られる | 実機実験が 12 月以降に集中する | シミュレーション側（P0-1・P0-2・P1-5）を先に進める。実機は E1 を最優先し、E2・E3 は代表条件に絞る |
| BPoL などの本文で、同じ比較がすでに行われていると分かる | H2 の新規性がなくなる | 研究課題を「送信時間制約下のコスト」（G2）と「実機校正つきの条件の特定」に寄せる。または M5（回復契機の送り直し）を本研究の提案として前に出す |
| 実機の台数・場所が足りず、屋外で T2・T3 を作れない | 実機の結論が机上（論理遮断）に限られる | 論理遮断で机上実験し、限界（リンクの理想化）を明記。屋外は E0 と T1 に絞る |
| E220 の未知のふるまい（内部バッファ、キャリアセンスの有無、RSSI バイトの意味） | シミュレーションとの不一致 | E0・E4 で差を測り、原因の候補として報告。データシートを確認 |
| 長い途絶（10〜30 分）の実機試行に時間がかかる | 試行回数が足りない | 長い途絶はシミュレーションを主にし、実機は 2 条件 × 10 試行に限る |
| 時刻同期が屋外で取れない | 片道遅延が出せない | ACK の往復時間（同じノードの単調時計）で評価する（M3・M4 のみ） |
| 送信予算の正しい上限が分からない | E3 の負荷条件が法令に合っているか判断できない | P0-0 で確認するまで、実機の高負荷条件は行わない |
| 計測用の変更が実証機の動作に影響する | 実証の失敗 | 実証機には入れない。入れる場合は無効化した状態でテストを通し、ユーザーの判断で |
