# 既存実装の監査（卒業研究の前提整理）

- 作成: 2026-10-23（Phase 1 の成果物）
- 対象: `Raspberry/`（ブランチ `feature/routing-phase1`, HEAD `69acf6c`）、`ReactNative/my-app`（ブランチ `develop` / `feature/ble-v2`）
- 方法: コードと文書を読んだだけ（コードは変更していない）。手元の Windows（Python 3.11.9）でユニットテストとシミュレータを実行した
- 関連: [research_plan.md](research_plan.md) / [related_work.md](related_work.md) / [experiment_plan.md](experiment_plan.md) / [implementation_tasks.md](implementation_tasks.md)

> **表記のルール**
> - **［コード］** コードを読んで確かめたこと
> - **［実行］** この PC で実行して確かめたこと
> - **［文書］** リポジトリ内の文書に書いてあるが、コードや実機では確かめていないこと
> - **［未確認］** 実機・現物を見ないと分からないこと
>
> 「実装がある」ことと「実機で正しく動く」ことは別に扱う。**実機の多台数・屋外の通信試験は 1 回も行われていない**（`ROUTING_PLAN.md` Phase 5 のチェックなし、`docs/hardware/productization/test_plan.md` 冒頭「実測値は 1 つもない」）。

---

## 1. システム構成

```mermaid
flowchart LR
  subgraph Phone["スマートフォン（Expo / React Native）"]
    APP["lib/ble2.ts + lib/bleProtocol.ts<br/>BLE v2 フレーム・配送状態表示<br/>（feature/ble-v2, 実機 BLE 未試験）"]
  end
  subgraph PiA["Raspberry Pi 4B ノード A"]
    BR["ble_final_version/adphone_ble_lpwa_bridge.py<br/>bless（GATT Peripheral）"]
    GW["mesh/gateway.py MeshGateway<br/>受信箱・送信箱（蓄積転送）"]
    ST[("mesh/store.py<br/>SQLite store.db")]
    RT["mesh/realtime.py RealtimeNode<br/>（単一スレッドのイベントループ）"]
    RO["mesh/reliable.py ReliableRouter (routed_v2)<br/>⊃ mesh/router.py ManagedFloodRouter (managed_v2)"]
    E220A["lora_e220_b.py → E220-900T22S(JP)<br/>UART 9600bps /dev/ttyS0"]
  end
  subgraph PiB["中継ノード B（同じソフト）"]
    RB["Router"]
  end
  subgraph PiC["ノード C"]
    RC["Router + Gateway"]
  end
  APP -- "BLE GATT（TX Write / RX・META Notify）" --> BR
  BR --> GW --> RO
  GW <--> ST
  RO <--> RT <--> E220A
  E220A -- "LoRa 920MHz（モジュール層は常に 0xFFFF 宛て）" --- RB
  RB --- RC
  FB["Firebase（Auth / Firestore / Messaging）"] -. "オンライン時のみ（研究範囲外）" .- APP
```

| 経路 | 方式・プロトコル | 根拠 |
|---|---|---|
| スマホ ↔ Pi | BLE GATT。Pi が Peripheral。Service `ad000001-…-0001`、TX/RX/META。v2 フレーム（3 バイトの見出し付きチャンク、1 チャンク最大 180B、通知 20ms 間隔） | ［コード］`ble_final_version/adphone_ble_lpwa_bridge.py`、`lpwa/mesh/bleproto.py` |
| Pi ↔ Pi | **LoRa P2P（LoRaWAN ではない）**。E220-900JP を固定送信モードで使い、モジュールのヘッダは常に 0xFFFF（全員宛て）。宛先・中継の判定は自前の v2 パケットヘッダで行う **独自の中継方式** | ［コード］`lpwa/lora_e220_b.py`、`lpwa/mesh/packet.py`、`setting.ini.example` の `transmission_method_type=2` |
| 無線設定（既定） | SF7 / BW125kHz / 13dBm / CR4/5。**実機の setting.ini は未確認** | ［コード］`setting.ini.example`［未確認］各台の値 |
| クラウド | Firebase はアプリのオンライン機能。メッシュ通信の経路には入っていない | ［コード］`ReactNative/my-app/lib/firebase.ts`（研究範囲外のため詳細は見ていない） |

### 1.1 ルーティング方式（3 種類が同じインターフェースで実装済み）

`mesh/core.py` の `Router` / `NodeContext` / `RadioPort` で無線・時刻から切り離してあり、**同じ Router のコードがシミュレータ（`sim/`）と実機（`mesh/realtime.py`）の両方で動く**［コード］。研究上、これが最大の資産（シミュレーションと実機でプロトコル実装が食い違わない）。

| 名前（`mesh.ROUTERS`） | クラス | 内容 | 実機で使える設定 |
|---|---|---|---|
| `flood_v1` | `mesh/flood_v1.py` `FloodRouterV1` | 旧方式（TTL 付き無条件フラッディング + 0〜500ms ジッタ）をシミュレータ用に移植したベースライン | 実機は旧コード（`--legacy`） |
| `managed_v2` | `mesh/router.py` `ManagedFloodRouter` | 管理型フラッディング（受信 RSSI と隣ノード数で待ち時間、他の中継を聞いたら取りやめ）。役割 `ROUTER`/`CLIENT`/`CLIENT_MUTE`。**ACK・再送なし** | `routing=flood` |
| `routed_v2` | `mesh/reliable.py` `ReliableRouter` | 上に加え、ユニキャストの ACK・再送（最大 `max_attempts=4`）、リンク品質表（`mesh/links.py` `LinkTable`）からのダイクストラ経路で DIRECT 送信、区間ごとの再送（立ち聞きで確認、`hop_retries=2`）、HOP_ACK、NACK、経路の切り替え、送信予算（`airtime_budget=360` 秒/時は仮の値） | `routing=routed`（既定） |

### 1.2 信頼性に関わる機能の実装状態

| 機能 | 状態 | 根拠（ファイル・関数・設定値） |
|---|---|---|
| メッセージ ID | 32bit。上位 16bit = 起動ごとの乱数、下位 16bit = 連番 | ［コード］`router.py` `ManagedFloodRouter._next_msg_id`、`_boot_id` |
| 重複排除 | `(src, msg_id, 断片番号, 試行回数)` を最大 2048 件・600 秒保持。受信箱は `UNIQUE(src, mesh_msg_id)` | ［コード］`router.py` `_is_seen` / `_mark_seen`、`reliable.py` `_dkey`、`store.py` `_SCHEMA` |
| ACK（端から端） | ユニキャストのみ。宛先が届いた経路を逆にたどって返す | ［コード］`reliable.py` `_send_ack` / `_on_ack` |
| 区間ごとの確認 | 次のノードの転送（最後は宛先の ACK）を立ち聞き。だめなら区間を 2 回まで再送 → NACK | ［コード］`reliable.py` `_send_tracked` / `_on_hop_timeout` / `_send_nack` |
| 再送（ルーター内） | 最大 4 試行。タイムアウトは経路長と 1 パケットの時間から計算し、試行ごとに ×1.5。DIRECT で 2 回失敗したらフラッディングに戻る | ［コード］`reliable.py` `_attempt` / `_e2e_timeout` / `_retry`。**ルーターがあきらめるまでの時間（以下 T_r）は式からの概算で数十秒〜数分。実測していない** |
| ブロードキャストの確認 | 隣の中継を聞いたら暗黙の ACK。聞こえなければ 1 回だけ再送 | ［コード］`reliable.py` `_broadcast_retry` |
| 蓄積転送 | **送信元の Pi の送信箱だけ**（`MeshGateway`）。ルーターが `send_failed` を出したら 5 分 → 10 分 → 20 分 …（上限 1 時間）おきに送り直し、24 時間で期限切れ。**中継ノードはメッセージを預からない**（DTN のカストディ転送ではない）。ブロードキャストは対象外 | ［コード］`gateway.py` `MeshGateway.on_event`（`retry_base=300`, `retry_max=3600`）/ `_tick`、`store.py` `outbox_due` / `outbox_expired`（`hold_sec=24*3600`） |
| 永続化 | 送信箱・受信箱は SQLite。再起動後、ACK 待ちだったものを送り直しに回す。鍵・NodeDB はファイル | ［コード］`store.py` `Store.recover`、`identity.py`、`nodedb.py` |
| 受信者不在時（スマホ未接続） | 受信箱に Pi ごとの連番で残し、スマホが HELLO で最後の連番を伝えると差分を送る | ［コード］`gateway.py` `_on_hello`、`store.py` `inbox_since` |
| ノード故障時 | 60 秒以上何も聞こえない相手は止まったとみなし、そのノードを経路に使わない。失敗したリンクは次に観測されるまで使わない | ［コード］`reliable.py` `node_silent_sec=60.0`、`links.py` `fail_node` / `fail` |
| BLE 切断時 | 送信箱・受信箱は BLE と独立に動く。再接続時に HELLO で差分を回収 | ［コード］`gateway.py`。［未確認］実機で BLE の再接続・MTU・通知の取りこぼし（`ROUTING_PLAN.md` Phase 5「実機での BLE 接続はまだ試していない」） |
| 送信予算（ARIB STD-T108） | 直近 1 時間の自ノードの送信時間が `airtime_budget × 0.8` を超えたらフラッディングの中継を止める | ［コード］`reliable.py` `budget_used`、`budget_drops`。**360 秒/時は仮の値**（コメントに明記） |
| キャリアセンス | シミュレータでは任意（既定は無効）。E220-900JP が実際に行うかは未確認 | ［コード］`sim/radio.py` `carrier_sense_dbm`［未確認］モジュールの挙動 |

### 1.3 監査で見つかった、研究に影響する点

1. **蓄積転送の再送でメッシュの `msg_id` が変わる**［コード］。`gateway.py` `_send_row` は送り直しのたびに `router.send()` を呼ぶため、新しい `msg_id` になる。ACK だけが失われて実は届いていた場合、宛先の受信箱の重複排除（`UNIQUE(src, mesh_msg_id)`）をすり抜け、**アプリ層で同じ内容が 2 回届く**可能性がある。蓄積転送を評価するなら、重複受信率を必ず測る必要がある（同時に、実験メッセージの ID は本文に埋め込まないと送り直しを追跡できない）。**→ 2026-10-23 にシミュレーションで再現**（P0-2, `tests/test_sim_faults.py` `test_lost_ack_makes_app_level_duplicate`）。実機では未確認。
2. **シミュレータに「断続的なリンク」と「ノードの復帰」がない**［コード］。`sim/radio.py` `Medium` のリンクは固定のシャドウイング + パケットごとのフェージングのみ。`sim/engine.py` `SimNode.kill` は永久停止で、復帰（再起動）がない。**→ 2026-10-23 に P0-1 で追加**（`sim/faults.py`、`SimNode.revive`。[implementation_tasks.md](implementation_tasks.md) §0）
3. **シミュレータに蓄積転送が入っていない**［コード］。`sim/scenarios.py` `_send` は `router.send()` を直接呼び、`MeshGateway` を通らない。ただし `MeshGateway` は `ctx`（`call_later`）と `wall`（時計）を差し替えられ、`Store(":memory:")` も使えるので、**大きな改造なしにシミュレータへ載せられる見込み**（P0 タスク）。**→ 2026-10-23 に P0-2 で対応**（`sim/gateway_harness.py`。`gateway.py` は無変更）
4. **固定中継は設定で再現できる**［コード］。`managed_v2` で中継させたいノードだけ `ROUTER`、他を `CLIENT_MUTE` にすれば、中継を 1 台に限定したフラッディングになる（`router.py` `_maybe_relay` の `CLIENT_MUTE` 判定）。`routed_v2` の DIRECT 転送には役割の判定がない（`reliable.py` `_on_direct`）ので、`routed_v2` では「固定中継」をきれいに作れない。
5. **v2 には疑似トポロジ（特定の相手を聞こえないことにする）機能がない**［コード］。旧 `node_mesh.py --peer` は鍵交換の相手を絞るだけで、電波の受信は絞らない。机上で多段の実験をするには、受信を捨てるフィルタ（論理的なリンク遮断）が要る。
6. **実機のログは人が読む文字列のみ**［コード］。`mesh_node.py` `_on_event` / ブリッジ `_mesh_on_event` は `logging` で整形済みの文字列を出すだけ。送信・受信・中継の各イベントを、メッセージ ID と時刻つきで機械可読に残す仕組みはない（`tools/mesh_drop_summary.py` は旧形式のログ用）。
7. **ノード間の時刻同期がない**［コード］。片道遅延を実機で測るには NTP/chrony 等で揃えるか、送信元で ACK までの往復時間を測る必要がある。
8. 文書の食い違い（研究には直接影響しない）［文書］: `CLAUDE.md` は `Raspberry/final_version/` と書くが実際は `ble_final_version/`。`Raspberry/README.md`「既知の課題」は「ルーティングは TTL つきフラッディングのまま」と古い。`論文/CANDAR/paper/先行研究調査-引継ぎ/` の旧メモには著者名・ファイルの誤りがある（[related_work.md](related_work.md) §1.2）。

---

## 2. 研究に利用できる既存機能

### 2.1 そのまま使えるもの

| 機能 | 使い道 | 根拠 |
|---|---|---|
| 3 種類のルーター（`flood_v1` / `managed_v2` / `routed_v2`） | 比較対象（実験計画の M1〜M3） | ［コード］`mesh/__init__.py` `ROUTERS` |
| 離散イベントシミュレータ | 大規模・多数試行・障害の系統的な変化 | ［実行］`python -m sim --router routed_v2 --scenario pairs20f --seeds 3` が動作（下表） |
| 無線モデル | LoRa 送信時間（Semtech の式）、UART 転送時間、対数距離減衰 + シャドウイング + フェージング、衝突（キャプチャ効果 6dB）、半二重、任意のキャリアセンス | ［コード］`sim/radio.py` `RadioParams` / `Medium.receptions` |
| 集計 | ユニキャスト到達率、ブロードキャスト到達率、1 メッセージあたりの送信数・電波占有時間、遅延 p50/p95、衝突率、ノードごとの最大占有時間（s/h）、ルーターの内部カウンタ（再送・区間再送・中継取りやめ等） | ［コード］`sim/metrics.py` `Metrics.summary`、`scenarios.py` `_router_stats` |
| シナリオ | `line5` / `grid9` / `random20` / `churn20`（3 台停止）/ `pairs20` / `pairs20f`（中継の要 3 台停止） | ［コード］`sim/scenarios.py` `SCENARIOS` |
| 結果の保存 | `--json` で seed ごとの結果 | ［コード］`sim/__main__.py` |
| ユニットテスト | 91 件（パケット・暗号・TOFU・中継の取りやめ・ACK・区間再送・NACK・経路切り替え・送信予算・ゲートウェイ・シミュレータ） | ［実行］`python -m unittest discover -s tests` → `Ran 91 tests ... OK` |
| 送信箱・受信箱（SQLite） | 蓄積転送の比較対象（M4） | ［コード］`mesh/store.py`、`mesh/gateway.py` |
| 対話 CLI | 実機での手動送信 | ［コード］`lpwa/mesh_node.py` |

［実行］2026-10-23 に再実行した `pairs20f`（20 台、中継の要 3 台を途中停止、**3 seed のみ**）:

| 方式 | ユニキャスト到達 | 停止後の到達 | 送信数/ユニキャスト | 遅延 p50 / p95 |
|---|---|---|---|---|
| `managed_v2` | 87.0% | 84.7% | 6.6 | 5.35s / 21.2s |
| `routed_v2` | 97.9% | 98.3% | 15.2 | 2.35s / 34.5s |

`ROUTING_PLAN.md` Phase 4 の 20 seed 平均（88.4% / 98.3%、送信数 6.6 / 13.0）と傾向は一致する。**いずれもシミュレーションの値で、無線モデルの数値は代表値（実機で校正していない）**。

### 2.2 計測のために追加が必要なもの

| 追加するもの | 理由 | 詳細 |
|---|---|---|
| 実機の構造化ログ（JSONL） | 送信側・中継側・受信側のイベントをメッセージ ID と時刻で結びつけるため | [experiment_plan.md](experiment_plan.md) §5、[implementation_tasks.md](implementation_tasks.md) P0-3 |
| 実験用のトラフィック発生器 | BLE やスマホ操作のばらつきを実験から外し、決まった間隔・本文長で送るため | P0-4 |
| 論理的なリンク遮断（受信フィルタ） | 机上で多段トポロジを作る・決まった時刻にリンクを切るため | P1-1 |
| シミュレータのリンク断続モデル・ノード復帰 | H2 の独立変数（途絶時間）を作るため | P0-1 |
| シミュレータへの送信箱の組み込み | M4（蓄積転送）をシミュレーションで評価するため | P0-2 |
| 指標の追加（締切つき到達率、アプリ層の重複、配送 1 件あたりの占有時間） | H2・H3 の従属変数 | P0-1 |
| 時刻同期の手順と記録 | 実機で片道遅延を出すため | P1-3 |

### 2.3 実験前に確認・修正が必要なもの（不安定または未確認）

| 項目 | 状態 | 対応 |
|---|---|---|
| E220 の実装形態・M0/M1 の配線・アンテナ型番 | ［未確認］記録が食い違う（`docs/hardware/productization/current_state.md` §2.1） | 実験前に全台の写真と `setting.ini` を記録 |
| 各台の OS・Python・コミット | ［未確認］Python 3.11 / 3.13 の記録が混在 | 全台で記録し、実験期間中は固定 |
| 1 リンクの成功率と RSSI・距離の関係 | ［未確認］測定値なし | E0（校正実験）で測る |
| 送信予算の上限値 | ［未確認］360 秒/時は仮の値 | ARIB STD-T108 と E220 の設定の対応を一次資料で確認 |
| BLE の実機動作 | ［未確認］ | 研究の主対象から外す（実験ではトラフィック発生器を使う） |
| 送り直し時の `msg_id` 変更による重複 | ［コード］潜在的な問題 | 研究では「測る対象」とする。修正するかは評価の後で決める（[implementation_tasks.md](implementation_tasks.md) P2-3） |

### 2.4 未実装のもの

- 中継ノードでの蓄積（カストディ転送、DTN 型の hop-by-hop 蓄積転送）
- リンクの回復を契機にした送り直し（送信箱は固定の指数バックオフのみ）
- ブロードキャストの蓄積転送
- 消費電力の計測（`test_plan.md` T-03/T-04 は計画のみ）
- スマホ同士の BLE 中継（`ROUTING_PLAN.md` Phase 6 候補）
