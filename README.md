# アドフォン — Raspberry Pi 側（BLE ペリフェラル / LPWA メッシュ）

災害時オフライン通信アプリ **アドフォン** のハードウェア側。
スマートフォンとは **BLE** で、拠点間は **LPWA（LoRa E220-900JP）** でつなぎ、
セルラー回線が落ちた状況でも災害情報を中継しつづける。

- アプリ本体（React Native）: `Okinawa-Rewave/adphone`
- 製品サイト: https://adphone-lp.vercel.app

---

## 全体像

```
   スマートフォン                Raspberry Pi 4B              別拠点の Pi
  ┌──────────────┐            ┌──────────────────┐          ┌──────────┐
  │  Expo App    │◀── BLE ───▶│ BLE Peripheral   │          │          │
  │  (Central)   │   GATT     │  "Adphone"       │          │          │
  └──────────────┘            │        ↕         │          │          │
                              │  LPWA ブリッジ    │◀ LoRa ──▶│  中継     │
                              │  (署名/暗号/TTL)  │  920MHz  │          │
                              └──────────────────┘          └──────────┘
```

スマホは BLE の Central、Pi は Peripheral。Pi が受け取ったメッセージを LoRa に流し、
別拠点の Pi が受けて、そこに繋がっているスマホへ配る。

---

## リポジトリ構成

```
ble_final_version/                 # 本番用 BLE-LPWA ブリッジ
  adphone_ble_lpwa_bridge.py       #   BLE GATT サーバー本体（622行）
  ble_reset.sh                     #   BlueZ の状態が壊れたときの復旧スクリプト
  requirements.txt

lpwa/                              # LPWA（LoRa）通信レイヤ
  lpwa.sh                          #   ワンコマンド CLI（起動・設定・テスト・systemd 登録）
  node_mesh.py                     #   公開鍵暗号メッシュノード（677行）
  adhoc_crypto.py                  #   暗号化アドホック通信ヘルパー（326行）
  adhoc.py                         #   平文アドホック通信（TTL 中継・重複排除）
  lora_e220_a.py / lora_e220_b.py  #   E220-900JP のシリアル制御
  node_a.py / node_b.py            #   1対1 通信の実装（メッシュの前段）
  rpi1_relay.py                    #   中継専用ノード
  config_code/                     #   E220 のレジスタ設定（モード切替・CUI/GUI 設定ツール）
  operation_code/                  #   送受信の動作確認コード
  tools/mesh_drop_summary.py       #   パケットロス集計
  ble/                             #   ブリッジの配置先（Pi 上のデプロイ用）

adphone_ble_server.py              # 旧: BLE サーバー単体（bless）
adphone_ble_server_bluezero.py     # 旧: bluezero 版の実装
pi1_bridge.py                      # 旧: ブリッジのプロトタイプ
```

---

## 1. BLE GATT サーバー

`ble_final_version/adphone_ble_lpwa_bridge.py`

`bless`（BlueZ / DBus バックエンド）で Pi を BLE ペリフェラル化し、`"Adphone-<node_name>"`（例: `Adphone-pi4`）として広告する。

- Android / iOS の Central から**複数同時接続**を受け付ける
- スマホとは **BLE プロトコル v2**（`lpwa/mesh/bleproto.py`、アプリ側は `lib/bleProtocol.ts`）でやり取りする。
  処理は `lpwa/mesh/gateway.py`
  - スマホが送ったメッセージをメッシュへ送り、**配送状態**（受付・送信済み・中継された・届いた・再送待ち・届かず）を返す
  - メッシュから届いたメッセージは**受信箱**（`config_code/state/store.db`）に残す。スマホは接続のたびに
    最後に受け取った連番を伝え、不在の間に届いたものを受け取る
  - 届かなかったメッセージは**送信箱**に残し、間隔を延ばしながら最大 24 時間送り直す（蓄積転送）
  - 全体宛てのメッセージは、同じ Pi につながっている他のスマホにも配る
  - 旧アプリの UTF-8 の生テキストも受け付ける（`target_address` へ送るだけ）
- 接続・切断のたびに META へ接続台数（1 バイト）を Notify し、
  アプリ側が「いま何台つながっているか」を表示できるようにしている
- `--legacy`（v1）では、TX への Write をそのまま全接続クライアントへ RX で配信する（旧方式）

### Characteristic 定義

UUID はアプリ側 `lib/ble2.ts` と**完全一致**させており、プロトコルの単一情報源としている。

| Characteristic | UUID | 方向 |
|---|---|---|
| Service | `ad000001-ad00-ad00-ad00-ad0000000001` | — |
| TX (Write) | `ad000001-ad00-ad00-ad00-ad0000000002` | App → Pi |
| RX (Notify) | `ad000001-ad00-ad00-ad00-ad0000000003` | Pi → App |
| META (Notify) | `ad000001-ad00-ad00-ad00-ad0000000004` | Pi → 全クライアント（接続数） |

---

## 2. LPWA メッシュ（公開鍵暗号つき）

`lpwa/node_mesh.py` / `lpwa/adhoc_crypto.py`

LoRa は誰でも受信できる。かつ帯域が細くパケット長も限られる。
そこで **「短いヘッダ + 認証つき暗号」** を自前で設計している。

### パケットフォーマット

```
  ┌──────────┬──────────┬──────────┬──────┬──────┐
  │ src_addr │ dest_addr│  msg_id  │ ttl  │ type │
  │  2 bytes │  2 bytes │  2 bytes │ 1 B  │ 1 B  │   = 8 bytes
  └──────────┴──────────┴──────────┴──────┴──────┘
```

| type | 内容 | サイズ |
|---|---|---|
| `ANNOUNCE` (0x01) | 自ノードの公開鍵を配る | header(8) + Ed25519 公開鍵(32) + X25519 公開鍵(32) = 72 B |
| `DATA` (0x02) | ユニキャスト（相手だけが読める） | header(8) + nonce(12) + 署名(64) + 暗号文(N) |
| `GROUP_DATA` (0x03) | グループ鍵ブロードキャスト（全員が読める） | 同上 + key_id |

- **署名**: Ed25519 — 誰が出した情報かを保証する（災害情報では発信者の真正性が決定的に重要）
- **鍵共有**: X25519 ECDH — 事前共有鍵を配らずにペアごとの共通鍵を導出する
- **暗号化**: AES-GCM — 暗号化と改ざん検知を同時に行う
- **中継**: TTL を 1 ずつ減らして転送。`src_addr + msg_id` で重複排除し、ループを止める。
  同時再送による衝突を避けるため、中継前に 0〜`relay_jitter_ms` のランダム遅延を置く
- **E220 層**: モジュールのヘッダは常にブロードキャスト(0xFFFF)で送る。宛先は上記ヘッダの `dest_addr` で判定する
  （特定アドレス宛てにすると途中のノードのモジュールがパケットを捨て、中継できないため）
- 自分宛でないパケットも**復号せずそのまま中継**する（中継ノードに内容を読ませない）

### 動作フロー

1. **起動** — Ed25519 / X25519 の鍵ペアを生成
2. **ANNOUNCE** — 自分の公開鍵をブロードキャストし、一定時間（既定 10 秒）他ノードの公開鍵を収集
3. **メインループ** — 宛先を指定して暗号化送信。受信パケットは署名検証 → 復号 → 表示 → TTL-1 で中継

---

## セットアップ

新しいラズパイをノードにする手順（OS の設定・配布物の作り方・自動起動・ラズパイ同士の通信テスト・つまずいたところ）は
[docs/setup_raspberry_pi.md](docs/setup_raspberry_pi.md) にまとめている。以下は概要。

### 必要なもの

- Raspberry Pi 4B（Raspberry Pi OS 64-bit / Python 3.11）
- LoRa モジュール E220-900JP（シリアル接続 `/dev/ttyS0`）

### インストール

```bash
# 1. BLE ブリッジ側
cd ble_final_version
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. LPWA 側（暗号処理に cryptography が必要）
cd ../lpwa
python3 -m venv .venv
source .venv/bin/activate
pip install pyserial cryptography

# 3. ノード設定
cp config_code/setting.ini.example config_code/setting.ini
# own_address を各ノードで別の値にする。group_key_hex を生成して設定する:
#   python3 -c "import os; print(os.urandom(32).hex())"
```

### 起動

`lpwa/lpwa.sh` がすべての操作をまとめている。

```bash
chmod +x lpwa.sh          # 初回のみ

./lpwa.sh status                       # 現在の設定を表示
./lpwa.sh config --own 1               # ノードアドレスを E220 に書き込む
./lpwa.sh bridge --crypto              # BLE-LPWA 暗号ブリッジを起動
./lpwa.sh mesh --own 1 --ttl 3         # 公開鍵暗号メッシュノードとして起動
./lpwa.sh test                         # 通信ロジックのテストを実行
```

メッシュ起動後は標準入力から操作する。

```
2 こちら避難所A、物資不足        # ノード2へユニキャスト暗号送信
gbcast 全体連絡：断水しています   # グループ鍵ブロードキャスト（全員が復号可）
```

### 自動起動（電源 ON でブリッジを立ち上げる）

```bash
./lpwa.sh service install   # systemd ユニットを生成して有効化
./lpwa.sh service log       # ログを追う
```

### 実験用のログ（研究用・既定では無効）

環境変数 `ADREN_EXPLOG_DIR` を付けて起動したときだけ、送信・受信・中継・配送・配送状態の変化を
JSONL で `<ADREN_EXPLOG_DIR>/<ADREN_EXPLOG_RUN>/<自ノードのアドレス>.jsonl` に書く（`lpwa/mesh/explog.py`）。
本文は書かない（実験 ID と長さだけ）。`setting.ini` のグループ鍵も伏せる。形式は
[docs/research/experiment_plan.md](docs/research/experiment_plan.md) §5。

```bash
ADREN_EXPLOG_DIR=$HOME/explog ADREN_EXPLOG_RUN=E1-T2-r01 python3 mesh_node.py
```

systemd のブリッジで使うときは、`systemctl edit adphone-bridge` で `[Service]` に
`Environment=ADREN_EXPLOG_DIR=/home/pi/explog` と `Environment=ADREN_EXPLOG_RUN=<試行ID>` を足す。
**実証・訓練で使う機材では、実証が終わるまで有効にしない**（`docs/hardware/productization/test_plan.md` のルール）。

### 実験用ノード（研究用・予備機のみ）

`lpwa/tools/exp_node.py` は、実験の設定（JSON）に従って M0〜M4 のどれかで起動し、決まったスケジュールで
実験 ID 入りのメッセージを送ってログを書く（BLE なし）。ブリッジと同じシリアルを使うので、
ブリッジが動いていると起動しない。手順は [lpwa/experiments/README.md](lpwa/experiments/README.md)。

### 分析（研究用・PC で）

`lpwa/analysis/` は、実機の実験用ノードのログとシミュレータの出力（`--event-log` / `--messages-out`）を同じ形で読み、
条件（`condition`）ごとの到達率・遅延・重複・送信の負荷と、試行を単位にした 95% 信頼区間、条件の比較、図を出す。

```bash
cd lpwa
python3 -m analysis.report results/E2/*.jsonl --out results/E2/report --compare E2-M3:E2-M4 --figures
```

### BLE がつながらないとき

```bash
sudo bash ble_final_version/ble_reset.sh
```

BlueZ の状態が壊れた場合のみ実行する。**毎回実行するとボンディング不一致を起こす**ため常用しない。

---

## テスト

`./lpwa.sh test` に通信ロジックの検証を組み込んでいる。

- **平文アドホック（`adhoc.py`）** — ヘッダ生成、重複破棄、自分の送信パケットのループ防止、
  TTL 3→2 の中継、TTL 1 での中継停止
- **暗号メッシュ（`adhoc_crypto.py`）** — グループ鍵での暗復号、`key_id` 不一致の検出、
  誤ったグループ鍵での `InvalidTag`、別人の署名での `InvalidSignature`、
  GROUP_DATA の中継時に TTL と type が保たれること、X25519 ECDH によるユニキャストの往復
- **`lpwa/tests/`** — E220 のフレーム分解、設定ファイルの読み込み、ブリッジの鍵待ち保留、
  シミュレータの無線モデル（送信時間・衝突・半二重）、現行ルーティングの TTL の振る舞い、
  v2 のパケット・分割・暗号・TOFU・中継の取りやめ・鍵の要求、ブリッジ v2 の BLE ↔ メッシュ往復、
  リンク品質表・DIRECT・区間ごとの再送・HOP_ACK・NACK・中継ノード停止時の経路切り替え・送信予算

### v2 メッシュ（管理型フラッディング）

ブリッジ（`./lpwa.sh bridge`）とメッシュノード（`./lpwa.sh mesh` → `mesh_node.py`）は v2 で動く。
旧方式は `--legacy` を付ける（**全ノードを同じ方式にそろえること**。v1 と v2 は通信できない）。

- 中継: 受信 RSSI と隣ノード数で待ち時間を決め、待っている間に他のノードの中継を聞いたら取りやめる
- ユニキャスト（`routing = routed`, 既定）: ACK で届いたことを確かめ、届かなければ再送する。
  見聞きしたパケットからリンク品質の表を作り、2 回目以降は最小コスト経路に沿って送る（DIRECT）。
  中継ノードが止まっても別の経路に切り替える。`routing = flood` にすると送信数は減るが ACK・再送はない
- 暗号: ユニキャストは X25519 + AES-GCM（署名なし）、ブロードキャストはグループ鍵 + Ed25519 署名
- 鍵: `lpwa/config_code/state/identity.key` に保存し、再起動しても変えない。他ノードの鍵は最初に受け取ったものに固定（TOFU）
- 設定（`setting.ini`）: `hop_limit` / `role`（CLIENT・ROUTER・CLIENT_MUTE）/ `node_name` / `group_key_hex` /
  `routing`（routed・flood）/ `airtime_budget_sec`（1 時間の送信時間の上限。既定 360 秒は仮の値）
- 設計とシミュレーション結果: [ROUTING_PLAN.md](ROUTING_PLAN.md) の Phase 3・4

### ルーティングシミュレータ

実機なしでルーティングの性能（到達率・送信数・衝突・遅延）を比べられる。詳細とベースラインの数値は
[ROUTING_PLAN.md](ROUTING_PLAN.md) の Phase 2 を参照。

```bash
cd lpwa
python3 -m sim                       # 全シナリオ（直線 5 台・格子 9 台・ランダム 20 台・途中停止）
python3 -m sim --scenario random20 --ttl 5 --seeds 20
python3 -m sim --router managed_v2 --routers 3   # v2 と、ROUTER 役 3 台
python3 -m sim --router routed_v2 --scenario pairs20f   # ACK・経路学習と、中継ノードの停止
```

研究用の障害モデルと指標（[docs/research/experiment_plan.md](docs/research/experiment_plan.md)）:

- 小さなトポロジ `line3`（直線）・`diamond4`（ダイヤモンド）・`ladder6`（はしご）。リンクのマスクで形を固定し、送信元 1 → 宛先の流れだけを流す
- 障害（`sim/faults.py`）: 決まった時間のリンクの途絶・ランダムな断続・ノードの停止と再起動（鍵と NodeDB は引き継ぎ、経路表などは消える）。`--faults` に JSON で渡す
- 切ったリンクの扱い `--cut-mode`: `blackout`（信号も干渉も届かない。既定）/ `filter`（受信側が捨てるだけで干渉は残る。実機の論理的なリンク遮断と同じ）
- 追加の指標: 締切つき到達率、アプリ層の重複、届いた 1 件あたりの送信数・電波の占有時間、障害の前後の到達率。`--messages-out` でメッセージ単位の JSONL
- 蓄積転送 `--store-forward`（`sim/gateway_harness.py`）: `off`（ルーターに直接送る。既定）/ `noretry`（送信箱を通すが送り直さない）/ `on`（実機と同じ送信箱で 5 分〜1 時間おきに送り直す）。`MeshGateway`・`Store` は実機と同じコード。ルーターがあきらめるまでの時間（T_r）・送り直しの回数・送信箱の最終状態も出す。長い途絶を見るときは `--drain` で試行の終わりを延ばす
- イベントログ `--event-log DIR`: 実機の実験用ログと同じ形式（JSONL）で、ノードごとの送信・受信・配送を書く。分析スクリプトの検算用
- 鍵の事前配布 `--prekeyed`: 全ノードが互いの鍵を知った状態で始める（実機の「鍵交換済み」と同じ条件）。研究用の `line3`・`diamond4`・`ladder6` は既定で有効、既存のシナリオは無効
- 障害を指定しなければ、結果は障害モデルを入れる前と同じ（`tests/fixtures/sim_golden.json` で確認）

```bash
cat > faults.json <<'EOF'
{"faults": [{"type": "link_outage", "links": "isolate:4", "start": 120, "duration": 600},
            {"type": "node_stop", "node": "central", "at": 60, "down_for": 300}]}
EOF
python3 -m sim --router routed_v2 --scenario diamond4 --seeds 20 --faults faults.json --messages-out m.jsonl
python3 -m sim --router managed_v2 --scenario diamond4 --default-role CLIENT_MUTE --role 2=ROUTER   # 固定中継
python3 -m sim --router routed_v2 --scenario diamond4 --seeds 20 --faults faults.json \
    --store-forward on --drain 3600   # 送信箱で送り直す（noretry と比べる）
```

### シミュレータの可視化

配置を画面で作り、パケットの動きを見ながら障害を入れられる（`lpwa/sim/viz/`）。計算は上のシミュレータそのもので、
画面はそのイベントを絵にしているだけ。無線モデルは校正前の代表値なので、到達率の絶対値は実機の予測にならない。

```bash
cd lpwa
pip install cryptography   # まだ入っていなければ（ルーターの暗号に使う）
python3 -m sim.viz --open  # http://127.0.0.1:8765/ を開く
```

- 道具: 選択と移動・送信（送信元→宛先の順に押す）・停止・切断・追加・配線・削除。ノードを動かすと距離に応じて RSSI が変わる（リンクごとのシャドウイングは保つ）
- 時間: 連続再生（×0.25〜×1000。電波の間は見えるように自動で減速する）、1 イベントずつ進める・戻す、スライダーでの巻き戻し
- 見られるもの: 電波の広がりと受信の結果（衝突・途絶など理由つき）、パケットのヘッダとバイト列、時間が重なった送信、ノードごとの経路・送信箱・リンク品質、メッセージごとに出た電波の一覧
- 方式は `experiment_plan.md` の M1〜M4 と旧方式 v1。構成は `sim/scenarios.py` のシナリオと同じ（同じ seed なら同じ配置）
- 記録を付けても結果が変わらないことは `tests/test_sim_viz.py` で確かめている（`run_scenario` の結果がすべて一致する）

---

## 既知の課題

- 実機での多台数・屋外の試験はまだ行っていない（[ROUTING_PLAN.md](ROUTING_PLAN.md) Phase 5）。
  シミュレータの無線モデルは代表値で、実機の測定で校正していない
- `lpwa/` と `work3/`（旧作業コピー）に重複したコードがある。`lpwa/` が最新版で、`work3/` は
  `.gitignore` で除外している
- 旧実装（`adphone_ble_server.py` など）がリポジトリ直下に残っている
