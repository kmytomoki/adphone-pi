# ルーティングの現状（2026-12-07 時点）

Pi どうし（LoRa / E220-900JP）とスマホ⇔Pi（BLE）で、メッセージがどう届くかをまとめる。
設計の経緯と今後の計画は [ROUTING_PLAN.md](../ROUTING_PLAN.md)、修正案は
[research/routing_revision_proposals.md](research/routing_revision_proposals.md) を見ること。
どの方式を参考にしたかは [§8](#8-参考にしたもの) にまとめた。

基準にしたコード: 実証機に配った **`feature/drill-meter-presence`（cefaa03、配布物 adren-pi-2026-11-27.tar.gz）**。
`feature/node-gnss` との違いは [§6](#6-ブランチの状況) を参照。

---

## 1. 全体の構成

```
スマホ ──BLE──▶ Pi（gateway） ──LoRa──▶ Pi ── … ──▶ Pi（gateway） ──BLE──▶ スマホ
               送信箱・受信箱          中継（router）              受信箱
```

| 段 | ファイル | 役割 |
|---|---|---|
| スマホ ⇔ Pi | `lpwa/mesh/gateway.py`・`store.py`・`bleproto.py` | BLE のフレームを組み立てて、メッシュへ送る。送信箱・受信箱を持ち、届かなかった分を送り直す（蓄積転送） |
| Pi ⇔ Pi | `lpwa/mesh/reliable.py`（`ReliableRouter`） | ACK・経路の学習・DIRECT 送信・区間ごとの再送 |
| 　└ 土台 | `lpwa/mesh/router.py`（`ManagedFloodRouter`） | 管理型フラッディング・ANNOUNCE・鍵待ち・重複判定・送信予算 |
| パケット | `lpwa/mesh/packet.py` | パケット v2 の形（14 B ヘッダ + path + 本文）・分割 |
| 設定 | `lpwa/mesh/config.py` | setting.ini からルーターを作る |
| 起動 | `ble_final_version/adphone_ble_lpwa_bridge.py` | BLE サーバーとメッシュをつなぐ本番のプログラム |

`setting.ini` の `routing` で方式を選ぶ。

| `routing` | 使うクラス | 内容 |
|---|---|---|
| `routed`（既定・実証機） | `ReliableRouter` | 下の §2〜§4 すべて |
| `flood` | `ManagedFloodRouter` | 管理型フラッディングだけ（ACK・経路学習・DIRECT なし） |

---

## 2. メッセージの種類ごとの届け方

パケットの種類（`packet.py` の `TYPE_*`）:

| 種類 | 用途 | 中継のしかた |
|---|---|---|
| ANNOUNCE | 鍵・役割・名前の通知。宛先つきなら「鍵の要求」 | フラッディング |
| GROUP_DATA | 全体あてのメッセージ（グループ鍵で暗号化） | フラッディング |
| DATA | 個別あてのメッセージ（ペア鍵で暗号化） | 経路を知らなければフラッディング、知っていれば DIRECT |
| ACK | 個別あてが届いたことを送信元へ返す（経路を中に入れる） | DIRECT（データが来た経路の逆） |
| NACK | DIRECT の途中で先へ渡せなかったことを送信元へ返す | DIRECT |
| HOP_ACK | DIRECT の 1 区間分の受領通知（前のノードだけへ） | 中継しない |

### 2.1 全体あて（GROUP_DATA）

1. フラッディングで送る（§3 の判断で各ノードが中継する）。
2. 送信元は、隣のだれかがそれを中継するのを聞いたら「届いた」とみなす（暗黙の ACK）。
3. 聞こえなければ 1 回だけ送り直す。それでも聞こえなければ `broadcast_unconfirmed` を出す。
   すでに受け取ったノードは送り直しを重複として捨てる（中継しない）。

### 2.2 個別あて（DATA）

```
鍵がない ──▶ 鍵の要求（宛先つき ANNOUNCE）を流し、最大 120 秒保留
   │
経路を知らない ──▶ ACK を求めてフラッディング ──▶ 宛先が来た経路の逆で ACK を返す
   │                                                    │
   │                                     送信元は ACK の中の経路を覚える
   ▼                                                    ▼
経路を知っている ──▶ DIRECT（経路上のノードだけが転送）
```

- **経路の決め方**: 最初に届いた道をそのまま使うのではない。受信したパケットの path には、
  各中継ノードがそれを受けたときの電波の余裕（RSSI − 受信感度, dB）が入っている。
  フラッディングのコピー（重複も含む）・DIRECT・ACK から「リンク a→b の品質」の表を作り
  （`links.py`、30 分で忘れる）、送るたびに最小コストの経路を求める。

  | 電波の余裕 | コスト |
  |---|---|
  | 10 dB 以上 | 1.0 |
  | 6〜9 dB | 1.5 |
  | 3〜5 dB | 3.0 |
  | 3 dB 未満 | 6.0 |
  | 不明 | 3.0 |

  リンクの平均コストが 3.0 を超える経路は使わず、フラッディングにする。
- **区間ごとの確認（DIRECT）**: 送ったノードは、次のノードがさらに転送するのを立ち聞きできたら
  （次が宛先なら宛先の ACK を聞けたら）「渡せた」とみなす。聞こえなければその区間だけ 2 回まで送り直し、
  それでもだめなら送信元へ NACK を返して、そのリンクを経路の候補から外す。
- **送信元から見た送り直し**: ACK が来なければ最大 4 回まで送る（待ち時間は回ごとに 1.5 倍）。
  DIRECT で 2 回失敗したら、経路を使わずフラッディングに戻す。4 回ともだめなら `send_failed`。

### 2.3 ANNOUNCE と鍵

- 起動後 0〜60 秒のどこかで 1 回、その後は 15 分 ±10% ごとに全体へ出す（`announce_interval_sec`）。
- 鍵は `state/identity.key` に保存し、相手の鍵は `state/nodedb.json` に残す。
- 相手の鍵は最初に受け取ったものに固定する（TOFU）。違う鍵の ANNOUNCE は `key_conflict` として拒否する。
- 鍵の要求（自分あての ANNOUNCE）を受けたら、全体へ ANNOUNCE を返す（他のノードも一度に鍵を覚える）。
  他のノードがすでに同じ相手の鍵を要求していたら、自分は要求を控える。

---

## 3. 中継するかどうかの判断（フラッディング）

受信したパケットを中継するまでの流れ（`router.py` `_on_flood` → `_maybe_relay` → `_do_relay`）:

| 順 | 判断 | 内容 |
|---|---|---|
| 1 | 重複 | 同じパケット（送信元 + msg_id + 分割番号 + 試行回数）を 600 秒以内に見ていたら中継しない。待ち中なら 7 の「取りやめ」に数える。全体あてと ANNOUNCE は試行回数を区別しない（送り直しを受け取り済みのノードは中継しない） |
| 2 | 自分あて | 自分あての DATA は受け取るだけで中継しない |
| 3 | 中継回数 | `hop_limit` が 0 で届いたら中継しない（中継のたびに 1 減る） |
| 4 | 役割 | `CLIENT_MUTE` は中継しない |
| 5 | 送信予算 | 直近 1 時間の自分の送信時間が予算の 80% を超えていたら中継しない（`routed` + `airtime_cap_mode=legacy` のとき） |
| 6 | 待ち時間 | 下の式で決めた時間だけ待ってから中継する |
| 7 | 取りやめ | 待っている間に同じパケットの中継を 1 回聞いたら、自分は中継しない（ROUTER は取りやめない） |

**待ち時間**（`_relay_delay`）:

- スロット = 1 パケットが隣に届いて処理されるまでの時間（UART 送信 + 電波 + UART 受信）
- 窓 = スロット × 2 × 隣のノード数（直近に聞こえた隣。最低 1）
- 受信した電波が**弱いほど早く**中継する（遠いノードのほうが新しい範囲を覆えるため）。
  強い電波で受けたノードは、窓を最大 2³ = 8 倍まで広げて、その中から乱数で選ぶ。
- 役割ごとの違い:

  | 役割 | 中継 |
  |---|---|
  | ROUTER | 窓の中から乱数ですぐ選ぶ。取りやめない |
  | CLIENT（既定） | 上の式で待つ。隣に ROUTER がいれば、ROUTER の窓の後ろで待つ |
  | CLIENT_MUTE | 中継しない |

**中継回数の上限**:

- `hop_limit` の既定は 3（送信元 + 中継 3 回 = 最大 4 ホップ届く）。
- アプリの HOP_CONFIG で Pi ごとに変えられる。変えた値は `state/overrides.json` に残り、setting.ini より優先する。
- 設定できる最大は 10（`MAX_HOP_LIMIT`）。ただし 2026-11 より前の版は 8 以上のパケットを捨てるので、
  8 以上は全ノードを 11/27 版以降にしてから使う。8 以上では path が伸びる分、1 パケットの本文が短くなる（7 以下は 158 B、10 なら 149 B）。

---

## 4. スマホ ⇔ Pi（gateway）

| 場面 | 動き |
|---|---|
| スマホが送る | 送信箱に入れてメッシュへ送り、配送状態（STATUS）をスマホへ返す |
| 届かなかった（`send_failed`・鍵待ちの期限切れ） | 送信箱に残し、5 分・10 分・20 分…（最大 1 時間）の間隔で送り直す。24 時間で諦める |
| メッシュから届いた | 受信箱に入れ（連番つき）、スマホへ通知する |
| スマホが（再）接続した | HELLO（端末 ID と最後に受け取った連番）を受けて、取りこぼした分とそのスマホが送ったメッセージの最新の配送状態を返す |
| 全体あてを送った | 同じ Pi につながっている他のスマホにも受信箱経由で見せる |

配送状態: 送信待ち（鍵待ち）→ 送信済み → 中継を確認（全体あて）／届いた（個別あて, ホップ数つき）／再送待ち／失敗。

設定で有効にするもの（既定は off。[routing_revision_proposals.md](research/routing_revision_proposals.md)）:

| 設定 | 内容 |
|---|---|
| `msg_dedup`（R2） | 送り直しても同じメッセージ ID（本文の先頭に 0xAE + 4 B）を付け、受け取る側が重複を捨てる。受け取る側の処理は設定によらず常に動く。ID を付けて送るのは全ノードを更新してから |
| `resend_on_recovery`（R1） | 再送待ちの宛先（または経路の次のノード）の電波が聞こえたら、次の送り直しを 0〜30 秒後に前倒しする（1 通あたり 3 回まで） |

---

## 5. 主な既定値

| 値 | 既定 | 場所 |
|---|---|---|
| `hop_limit` | 3（最大 10） | setting.ini / overrides.json |
| 役割 | CLIENT | setting.ini `role` |
| ANNOUNCE の間隔 | 900 秒 ±10%（起動時は 0〜60 秒） | setting.ini `announce_interval_sec` |
| 重複を覚える時間 | 600 秒（最大 2048 件） | `router.py` `seen_ttl` |
| 中継の取りやめ | 同じ中継を 1 回聞いたら | `router.py` `cancel_threshold` |
| 鍵待ちの保留 | 120 秒 | `router.py` `pending_hold` |
| 鍵の要求の間隔 | 同じ相手へ 30 秒に 1 回まで | `router.py` `key_request_gap` |
| 送り直し（送信元） | 最大 4 回、DIRECT は 2 回まで | `reliable.py` `max_attempts`・`direct_attempts` |
| 区間ごとの送り直し | 2 回 | `reliable.py` `hop_retries` |
| 経路（リンク表）を覚える時間 | 1800 秒 | `reliable.py` `route_ttl` |
| 送信予算 | 1 時間あたり 360 秒の 80%（**仮の値**） | setting.ini `airtime_budget_sec` |
| 送信箱の送り直し | 300 秒から倍々、最大 3600 秒、24 時間保持 | `gateway.py`・`store.py` |

待ち時間・タイムアウトは SF と帯域（setting.ini の `sf`・`bw`）から計算する。実証機は SF9・125 kHz。

---

## 6. ブランチの状況

| ブランチ | 内容 |
|---|---|
| `feature/drill-meter-presence`（cefaa03 / 6f25824） | **実証機の版**。この文書の基準 |
| `feature/node-gnss`（a4615a2） | 11/20（fc9fc41）で分かれた。上のブランチの 11/20 以降の変更を含まない |

`feature/node-gnss` に入っていないもの: 中継回数の上限 10（node-gnss では 7）、R1・R2、電波の使用量メーター、
生存の確認（NODES の `seen_sec`・`direct_sec`）、doctor / setup、BLE の広告名 `Adphone-<node_name>`。

---

## 7. 削除した旧コード

2026-12 に、本番の経路に乗らない旧コードを削除した。履歴は 37b4e46 までに残っている。

| 削除したもの | 何だったか |
|---|---|
| `lpwa/adhoc.py`・`lpwa/adhoc_crypto.py`、ブリッジの `--legacy` | v1（TTL つきの無条件フラッディング） |
| `lpwa/node_mesh.py` | v1 の対話 CLI。v2 は `lpwa/mesh_node.py` |
| `lpwa/node_a.py`・`lpwa/node_b.py`・`lpwa/rpi1_relay.py`・`lpwa/lora_e220_a.py`・`lpwa/setup_raspi4B.sh`・`lpwa/setup_raspi5.sh`・`pi1_bridge.py` | 初期の送受信・中継の試作とそのセットアップ |
| `lpwa/ble/adphone_ble_lpwa_bridge.py`・`adphone_ble_server.py`・`adphone_ble_server_bluezero.py` | 旧ブリッジ・旧 BLE サーバー。本番は `ble_final_version/` |
| setting.ini の `ttl`・`announce_wait_sec`・`relay_jitter_ms`（設定例から） | v1 の設定。v2 は `hop_limit` を使う。古い setting.ini に残っていても無視される |

ブリッジは古い起動コマンドの `--ttl` / `--crypto` / `--peer` を受け付けて無視する（警告だけ出す）。`--legacy` はエラーで止まる。

残したもの:

- `lpwa/mesh/flood_v1.py`: v1 をシミュレータで比べるためのベースライン（研究の比較に使う）
- `lpwa/operation_code/`: E220 の生の送受信（`./lpwa.sh send` / `receive`）。ルーティングとは関係ないデバッグ用

[ROUTING_PLAN.md](../ROUTING_PLAN.md) §0「現状の課題」の表は 2026-10-01 時点のもの。
ユニキャストのフラッディング・ACK なし・鍵の揮発・msg_id の重複などは、この文書の時点では解消している。

---

## 8. 参考にしたもの

設計の方針は「E220-900JP を使い続け、既存の LoRa メッシュ（Meshtastic・MeshCore）のアルゴリズムを移植して自前で実装する」
（[ROUTING_PLAN.md](../ROUTING_PLAN.md) 冒頭）。コードをそのまま取り込んだものはなく、考え方を E220（UART 経由で受信が遅れて分かる）に合わせて作り直している。

### 8.1 機能ごとの手本

| この文書の機能 | 手本 | 取り入れたこと | ADREN で変えたこと |
|---|---|---|---|
| 管理型フラッディング（§3） | Meshtastic [1] | 弱い電波で受けたノードほど早く中継し、待っている間に同じパケットの中継を聞いたら取りやめる | 待ち時間の単位を「UART 送信 + 電波 + UART 受信」の 1 パケット分にし、窓を隣ノードの数に比例させた。値はシミュレータで決めた（ROUTING_PLAN.md §3.1・Phase 3） |
| `hop_limit` / `hop_start` | Meshtastic [1] | 残りの中継回数と送信時の値を両方持ち、何ホップ通ったかを分かるようにする | 上限を 7 → 10 に（2026-11-27） |
| ノードの役割 ROUTER / CLIENT / CLIENT_MUTE | Meshtastic [1]・MeshCore [3] | 固定局を優先して中継させる、中継しない端末を作る | 隣に ROUTER がいる CLIENT は ROUTER の窓の後ろで待つ |
| 全体あての暗黙の ACK（§2.1） | Meshtastic [1] | 隣が中継するのを聞けたら「届いた」とみなす | 聞こえなければ 1 回だけ送り直す |
| 経路学習と DIRECT 送信（§2.2） | MeshCore [3] | 初回はフラッディングし、宛先が通ってきた経路を ACK で返し、以後はその経路だけで送る | 経路を 1 本覚えるのではなく、リンク品質の表から毎回最小コスト経路を求める（ROUTING_PLAN.md §3.2「実装での変更」） |
| リンクのコスト（§2.2 の表） | ETX [5]（考え方のみ） | 「1 回で届く見込みが低いリンクほど高くつく」コストの和で経路を選ぶ | 再送回数は測らず、受信時の電波の余裕（dB）を 4 段階のコストに置き換えた。段階の値は自前 |
| 区間ごとの再送（立ち聞き） | Meshtastic [1] | E220 は受信したかを返さないので、次のノードがさらに転送するのを聞いて届いたと判断する | 前の区間が聞き逃して送り直してきたときは転送し直さず、HOP_ACK だけ返す |
| 蓄積転送（§4） | MeshCore Room Server [3]・Meshtastic Store & Forward [2] | 届かなかった・不在だった相手あての分を中継機が持っておく | Pi の送信箱・受信箱（SQLite）に持ち、スマホの再接続（HELLO）で取りこぼしを渡す |
| 鍵とアドレスの結びつき（§2.3） | Reticulum [4]（考え方のみ） | 身元（公開鍵）とアドレスを結びつけ、署名つきで名乗る | Reticulum そのものは使わない（E220 は RNode として使えないため）。鍵は最初に受け取ったものに固定する（TOFU） |

採らなかったもの:

- Reticulum への全面移行（E220 を RNode として使えず、SerialInterface 経由の動作も未検証のため。ROUTING_PLAN.md 冒頭）
- Meshtastic 2.6 以降の next-hop 方式（各ノードが「宛先 → 次ホップ」を覚える）。状態が各ノードに散らばるので、台数の少ない ADREN では MeshCore 方式のほうが追いやすい（ROUTING_PLAN.md §3.2）

### 8.2 計算と規則

| 使っているところ | 出典 |
|---|---|
| 送信時間（`mesh/airtime.py`）、待ち時間とタイムアウトの計算 | Semtech AN1200.13「LoRa Modem Designer's Guide」の送信時間の式 [6] |
| 送信予算（1 時間 360 秒、`mesh/airtime_cap.py`） | ARIB STD-T108 [7]。**本文は未確認**で、360 秒は仮の値（E220-900JP の設定と ARIB の区分を確かめてから決める） |

### 8.3 自前で決めたもの

次は既存の方式ではなく、ADREN のシミュレータ（`lpwa/sim/`）や実証の振り返りから決めた。

- 管理型フラッディングの待ち窓の大きさ・電波の強さによる倍率（ROUTING_PLAN.md Phase 3）
- リンクのコストの段階、DIRECT をあきらめるまでの回数などの既定値（ROUTING_PLAN.md Phase 4）
- R1（電波の回復を合図に送り直す）・R2（送り直しでも同じメッセージ ID を使う）: 中間発表の振り返りから（[research/routing_revision_proposals.md](research/routing_revision_proposals.md)）
- 電波の使用量メーター・生存の確認（[research/node_presence_and_airtime_meter.md](research/node_presence_and_airtime_meter.md)）

研究としての先行研究（LoRa マルチホップ・災害通信・DTN など）の比較は [research/related_work.md](research/related_work.md) にまとめている。
ルーティングの実装そのものの手本は上の [1]〜[5] だけ。

### 8.4 文献

1. Meshtastic, "Mesh Broadcast Algorithm." https://meshtastic.org/docs/overview/mesh-algo/
2. Meshtastic, "Store & Forward Module." https://meshtastic.org/docs/configuration/module/store-and-forward-module/
3. MeshCore. https://github.com/meshcore-dev/MeshCore
4. Reticulum Network Stack, "Understanding Reticulum." https://reticulum.network/manual/understanding.html
5. D. S. J. De Couto, D. Aguayo, J. Bicket, R. Morris, "A High-Throughput Path Metric for Multi-Hop Wireless Routing," in *Proc. ACM MobiCom 2003*.
6. Semtech, AN1200.13 "LoRa Modem Designer's Guide."
7. ARIB STD-T108「920MHz帯テレメータ用、テレコントロール用及びデータ伝送用無線設備」
