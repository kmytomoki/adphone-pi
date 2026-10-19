# ADREN ノード 現状調査（ハードウェア・ソフトウェア）

- 作成: 2026-10-20
- 対象: `adphone/` 配下のリポジトリと資料（読み取りのみ。コード・設定・サービス定義は一切変更していない）
- 関連: [target_architecture.md](target_architecture.md) / [pcb_design_plan.md](pcb_design_plan.md) / [bom.csv](bom.csv) / [test_plan.md](test_plan.md) / [open_questions.md](open_questions.md)

> **この文書の書き方**
> - 「事実」はリポジトリ内のファイルで確認できたことだけを書き、根拠のパスを付ける。
> - 「動作確認済み」と書くのは、作業記録（ROUTING_PLAN.md の実装メモ・社内メモ）に実機で確かめた記載があるものだけ。
>   コードがあることと、実機で動いたことは区別する。
> - 実機の配線・部品の個体・電源・アンテナは**この PC からは見えない**。コードのコメントや BOM に書かれていても、
>   現物と一致しているかは「要確認」とする。
> - 製品名は ADREN。コード・パスに残る旧称（Adphone / アドフォン）は動作に関わるため、そのまま引用している。

---

## 0. 結論（要約）

1. **現行ノードは「Raspberry Pi 4B ＋ E220-900T22S(JP)（LoRa, 920MHz, UART）」の構成で、BLE は Pi 4 内蔵の Bluetooth を使う。** 専用基板はなく、LoRa モジュールは市販の評価ボード/HAT かジャンパ配線でつないでいる（どちらかは要確認）。
2. **ソフトウェアは試作の域を超えて厚い。** 管理型フラッディング・ACK・経路学習・蓄積転送（SQLite・24 時間）・BLE プロトコル v2・systemd 自動起動まで実装済みで、単体テストとシミュレータもある（`Raspberry/lpwa/mesh/`, `lpwa/tests/`, `lpwa/sim/`）。
3. **一方、ハードウェアの「製品としての機能」はほぼ何もない。** 電源は市販モバイルバッテリー直結で、電圧・電流・残量・温度・停電の監視コードは存在しない。RTC もなく、電源断からの時刻復帰の手段がない。
4. **GPS はノード側には実装されていない。** 位置情報はスマホの GPS（`expo-location`）から取っている。L76K GPS は BOM に「購入予定」として載っているだけで、Pi 側のコードはない。
5. **ESP32 は実装・接続のどちらにも存在しない**（事業計画・調査資料に候補として出てくるだけ）。
6. **実機での多台数・屋外の通信試験は未実施。** 消費電流・稼働時間の実測値もリポジトリ内に存在しない（BOM v2 自身が「最優先の未測定項目」としている）。
7. 2026-11-20（沖縄県総合防災訓練）・11-27〜28（徳島県）の実証は **LoRa 版・Pi 4 構成で行う**と決まっている（社内メモ）。HaLow（BC-11AH-A2）は 1 対 1 の疎通手順書があるのみで、11 月の範囲外。

---

## 1. 調査したもの

| 種別 | パス | 内容 |
|---|---|---|
| Pi 側リポジトリ（git, branch `feature/routing-phase1`） | `Raspberry/` | README.md, ROUTING_PLAN.md, `ble_final_version/`, `lpwa/`, `halow/` |
| アプリ（git, branch `develop`） | `ReactNative/my-app/` | `lib/ble2.ts`, `lib/bleProtocol.ts`, `contexts/`, `lib/db.ts`, package.json |
| 原価・BOM（正本） | `documents/mydoc-git/.company/departments/finance/` | `原価とBOM.md`, `BOM_ADREN端末_v2.xlsx`（2026-09-21） |
| 旧 BOM | `documents/BOM_アドフォン端末.xlsx`（2026-08-21） | LoRa 版 / HaLow 版の 1 台あたり部材 |
| 開発状況 | `documents/mydoc-git/.company/departments/dev/STATE.md`, `実証計画.md` | 技適・調達・屋外設置の論点 |
| Pi 初期設定メモ | `Raspberry/lpwa/raspi+lpwaセッティング.docx` | Buster 時代の E220 セットアップ手順 |
| 論文原稿（不採択。研究記録として参照のみ） | `論文/CANDAR/paper/sections/03_system_design.tex` | ブリッジ構成の記述 |
| 外部（部品の公開仕様） | スイッチサイエンス商品ページ | E220-900T22S(JP) R2, DTH-RPLR-LA（§3 の注記） |

調査しなかった/できなかったもの: 実機の Pi（SSH 不可）、`/etc/os-release`・`/boot/firmware/config.txt`・実際の systemd ユニット、配線写真、購入記録の現物。

---

## 2. 現状のハードウェア構成

| 項目 | 現状 | 根拠 | 不明点 | 製品化に向けた対応 |
|---|---|---|---|---|
| メインコンピューター | Raspberry Pi 4 Model B 4GB（研究室経費で 8 台購入依頼済み） | `Raspberry/README.md`「必要なもの」、`lpwa/lora_e220_b.py` 冒頭（"RaspberryPi 4B"）、BOM v2 `BOM_Prototype` No.1、`dev/STATE.md` L35-39 | 実際に手元にある台数・RAM 容量の内訳。10 台目以降の調達 | 初号機基板は Pi 4B に載せる。CM4/SoM 化は 11 月実証の判断ゲート（BOM v2 `量産判断ゲート` G4/G5）の後 |
| OS・実行環境 | **記録が食い違う。** 最新の記録は Raspberry Pi OS ＋ Python 3.13（2026-10-19 配置）。README は「64-bit / Python 3.11」。初期設定メモは「2021-12-02 Buster armhf」。`config_code/.venv` は Python 3.7 | 社内作業メモ（2026-10-19 の配置記録）、`Raspberry/README.md` L133、`lpwa/raspi+lpwaセッティング.docx`、`lpwa/setup_raspi4B.sh`（Python 3.7 分岐）、`lpwa/config_code/.venv/lib/python3.7` | 各台の OS リリース名・32/64bit・カーネル版。全台で同じか | 実機で `cat /etc/os-release; uname -a; python3 -V` を記録し、OS イメージを 1 つに固定する（基板の dtoverlay 設定もこれに依存） |
| 無線モジュール | LoRa: E220-900T22S(JP)（R2 かは要確認）。BLE: Pi 4 内蔵。HaLow: BC-11AH-A2 を 8 台購入依頼済みだが 11 月は使わない | `lpwa/lora_e220_b.py`、`ble_final_version/adphone_ble_lpwa_bridge.py`、`halow/README.md`、BOM v2 | E220 が無印か R2 か。評価ボード（EV2）・HAT（DTH-RPLR 系）・ジャンパ直結のどれか | 基板化の対象は LoRa（E220）。HaLow は 40 ピンを占有し、IRQ に GPIO5 を使うため初号機基板では載せない（§6） |
| LoRa／LPWA | E220-900JP を UART（`/dev/ttyS0`, 9600bps）で制御。モジュール層は常にブロードキャスト（0xFFFF）、上位に自前のメッシュ（v2: 管理型フラッディング＋ACK・経路学習・区間再送・送信予算）と暗号（X25519/AES-GCM/Ed25519） | `lpwa/lora_e220_b.py` L104-110、`lpwa/mesh/*.py`、`lpwa/config_code/setting.ini.example`、`ROUTING_PLAN.md` | 送信出力・SF・BW の実機設定値（`setting.ini.example` は sf=7, bw=125, transmitting_power=13 だが Pi 側の実ファイルは見ていない）。送信予算 `airtime_budget_sec=360` は「仮の値」と明記 | E220 は工事設計認証済みモジュールとして**無改造で**基板に載せ、RF 配線を基板に持たない（IPEX→SMA）。ARIB STD-T108 の送信時間制限を確認して送信予算を確定 |
| BLE | Pi が Peripheral（bless 0.3.0 / BlueZ）。名前 "Adphone"、Service `ad000001-…-0001`、TX/RX/META の 3 Characteristic。プロトコル v2（3 バイト見出し付きチャンク、最大 180B、通知間隔 20ms）。BlueZ の `MaxConnections = 10` を設定するリセットスクリプトあり | `ble_final_version/adphone_ble_lpwa_bridge.py`、`lpwa/mesh/bleproto.py`、`ble_final_version/ble_reset.sh`、アプリ `lib/ble2.ts` L39, L124, L472（Android は MTU 247 を要求） | 同時接続できる実台数、通信距離、HAT を重ねたときの BLE 受信感度の変化 | 基板は Pi 4 の内蔵アンテナ付近を GND ベタで覆わない（§6）。BLE 自体は Pi 内蔵のまま |
| GPS | **ノード側は未実装。** 位置はスマホの GPS（`expo-location`）で取得し投稿に付与。L76K（Waveshare 23721）は BOM に購入予定として記載のみ | `ReactNative/my-app/components/CreatePostModal.tsx` L29/L97、`app/map/index.tsx` L24/L248、BOM v2 No.8、Pi 側コードに GPS/NMEA の記述なし（`git grep` で確認） | L76K を購入済みか。過去に話題に出た「L76X」の現物があるか | ノードに GNSS が要るかは BOM v2 `製品要求仕様` No.13（方針 A/B/C）で未決。初号機基板はモジュールを差せる口と電源 ON/OFF だけ用意（実装は任意） |
| 電源・バッテリー | 市販 USB PD モバイルバッテリー（10,000mAh / 5V3A 想定）を Pi 4 の USB-C に直結。**型番・容量の実物は未記録。** 電源監視なし | BOM v2 No.9（「推定」「稼働時間の実測がまだ無い」）、Pi 側コードに電圧・電流・`get_throttled` の監視なし | 実際に使っているバッテリーの型番・出力・PD 対応・パススルー可否。Pi 4 ＋ E220 の消費電流 | 初号機は市販 PSE 品を継続し、基板は「入力保護＋電流・電圧の計測＋停電検知」を担う。独自のリチウム充電回路は作らない |
| 外部インターフェース | GPIO14/15（UART, E220）。E220 の M0/M1 は**記録が食い違う**（GND 直結 or GPIO5/6）。AUX は未使用。I2C・SPI はノードのコードでは未使用。USB・Ethernet もノード機能では未使用（保守用の SSH は Wi-Fi） | `lpwa/lora_e220_b.py` L9-15（M0/M1=GND, AUX 未接続）、`lpwa/config_code/mode3_2.py`・`operation_code/mode0_2.py`（M0=GPIO5, M1=GPIO6 を BCM で駆動）、`raspi+lpwaセッティング.docx`（DTH-RPLR のサンプルコードを使用） | 実機で M0/M1 がどちらの配線か。AUX の接続有無 | 基板では M0/M1/AUX を GPIO に配線し、ソフトからモード切替・送信完了検知ができるようにする |
| 筐体 | 汎用ケース / 3D プリント、屋内前提（推定値） | BOM v2 No.12、`製品要求仕様` No.1-7（IP 等級・設置方法すべて未決） | 11 月の実証で何に入れるか。屋外 12:00〜15:30 の直射日光下での温度 | 初号機基板の外形は Pi 4 と同じ 85×56mm・同じ取付穴にし、市販防水ボックスへの収納を前提にする |
| スマートフォンとの接続 | BLE v2（HELLO/INFO/MSG/STATUS/NODES）。再接続は 1,5,15,30,60,60,60 秒で打ち切り。旧 UTF-8 生テキストも受理 | `lib/ble2.ts` L126、`lpwa/mesh/gateway.py`、`lpwa/mesh/bleproto.py` | 実機での MTU・通知取りこぼし（ROUTING_PLAN Phase 5 の「実機で確かめること」） | 変更なし（基板の対象外） |
| メッセージ保存 | Pi: SQLite `config_code/state/store.db`（受信箱 500 件・送信箱 200 件・保持 24 時間・指数的な再送 5 分〜1 時間）。鍵 `state/identity.key`、`state/nodedb.json`。アプリ: LPWA チャットは AsyncStorage、防災データは SQLite `bousai.db` | `lpwa/mesh/store.py` L79-80、`lpwa/mesh/gateway.py` L40、`ble_final_version/adphone_ble_lpwa_bridge.py` L617、`contexts/LpwaChatContext.tsx` L4、`lib/db.ts` | microSD の耐久性・突然の電源断での破損有無 | **時刻（`time.time`）で保持期限を判定しているが、Pi 4 に RTC がない**ため、オフラインで電源断すると時刻が狂う。基板に RTC を載せる（§6）。電源断検知と安全停止も基板で支援 |
| ノード間の中継処理 | v2: RSSI と隣接数で待ち時間を決める管理型フラッディング、ユニキャストは ACK・経路学習（DIRECT）・区間再送、役割 CLIENT/ROUTER/CLIENT_MUTE、hop_limit=3 | `lpwa/mesh/router.py`, `reliable.py`, `links.py`, `ROUTING_PLAN.md` §3 | 実機での 1 リンク成功率・RSSI と距離の関係（ROUTING_PLAN Phase 5 の未完了項目） | 変更なし。基板の AUX 配線で送信完了を正確に取れるとスロット推定（ROUTING_PLAN §3.1 注記）の改善余地がある |
| 状態監視・障害復旧 | systemd `adphone-bridge`（`Restart=on-failure`, `RestartSec=10`, `StartLimitIntervalSec=0`, 起動前に `rfkill unblock bluetooth`）。BlueZ 破損時は手動の `ble_reset.sh`。電源・温度・ハードウェア watchdog の監視なし | `lpwa/lpwa.sh` L530-570、`ble_final_version/ble_reset.sh` | 実機のユニットが lpwa.sh の生成物と一致しているか。過去の `adphone-ble.service` は**リポジトリ内に見当たらない**（現在の名前は `adphone-bridge`） | 基板: 電流・電圧・温度センサ、停電検知入力、状態 LED、シャットダウンボタン。ソフト: 計測ログの常時記録（基板到着後、承認を得てから実装） |

### 2.1 E220 の接続方法が食い違っている件（要確認・優先度高）

| 記録 | M0/M1 | AUX | 電源 | 出典 |
|---|---|---|---|---|
| ドライバのコメント | GND 直結（Low 固定） | 未接続でも可 | 5V（Pin 4） | `lpwa/lora_e220_b.py` L9-15 |
| 設定スクリプト | GPIO5 / GPIO6（BCM）を High にして設定モード、Low に戻して通常モード | — | — | `lpwa/config_code/mode3_2.py`, `lpwa/operation_code/mode0_2.py` |
| 初期設定メモ | DTH-RPLR（クレアリンクテクノロジー製 Pi 用 LoRa HAT）のサンプルコードを使用 | — | — | `lpwa/raspi+lpwaセッティング.docx` |
| BOM v1/v2 | 「M0/M1 を GND 固定」、評価ボード EV2 ＋ジャンパ。ポートを `/dev/ttyAMA0`・`lora_e220_a.py` と記載 | — | — | BOM v2 `BOM_Prototype` No.3-4 |
| 公開仕様（DTH-RPLR-LA） | M0=GPIO5, M1=GPIO6 | GPIO25 | Pi の +5V | [スイッチサイエンス 8674](https://www.switch-science.com/products/8674) |

設定スクリプトのピン（GPIO5/6）は DTH-RPLR の公開ピン割り当てと一致するため、**少なくとも過去に DTH-RPLR 系 HAT を使っていた可能性が高い**（推測）。現在の 10 台が HAT・EV2・直結のどれかは写真で確認する必要がある。なお BOM の `/dev/ttyAMA0`・`lora_e220_a.py` は Raspberry Pi 5 用の別ファイルで、Pi 4 の本番経路（`lora_e220_b.py` → `/dev/ttyS0`）とは異なる（BOM の記載誤りの可能性）。

### 2.2 E220-900T22S(JP) の公開仕様（参考。正式値はメーカーのデータシートで確認する）

[スイッチサイエンスの R2 商品ページ](https://www.switch-science.com/products/10453)に記載の値（2026-10-20 閲覧）: 電源 Vcc 3.1〜5.5V（低電圧モード 2.2〜5.5V）、送信 43mA・受信 8.2mA（いずれも 3.3V 時）、送信出力 13dBm（20mW 以下）、920.6〜928.0MHz、UART・3.3V TTL、アンテナは IPEX、16×26×3mm、LoRa チップ LLCC68、動作温度 −45〜85℃。**工事設計認証の番号と、認証に含まれるアンテナの条件はこのページに記載がない**（メーカー資料で確認が要る）。

---

## 3. 現状のソフトウェア構成

### 3.1 Raspberry Pi 側（`Raspberry/`）

| レイヤ | 実装 | 状態 |
|---|---|---|
| 起動 | systemd `adphone-bridge` → `.venv/bin/python3 -B ble_final_version/adphone_ble_lpwa_bridge.py`（root 実行） | 実装済み。2026-10-19 に再起動後のスマホ接続まで確認したという作業記録あり |
| BLE GATT | `bless`（BlueZ/DBus） | 実装済み |
| BLE ↔ メッシュ | `lpwa/mesh/gateway.py`・`bleproto.py`・`store.py` | 実装済み（単体テストあり: `lpwa/tests/test_bridge_v2.py`, `test_gateway.py`） |
| メッシュ | `lpwa/mesh/router.py`（管理型フラッディング）・`reliable.py`（ACK・経路学習）・`identity.py`（鍵・TOFU）・`nodedb.py`・`airtime.py` | 実装済み・シミュレータ評価済み（`ROUTING_PLAN.md` Phase 2-4）。**実機の屋外多台数試験は未実施**（同 Phase 5 のチェックなし） |
| 無線ドライバ | `lpwa/lora_e220_b.py`（`/dev/ttyS0`, 9600bps, 外層フレーム magic/len/CRC16） | 実装済み |
| E220 設定 | `lpwa/config_code/config_cui.py`（GPIO5/6 でモード切替 → レジスタ書込み） | 実装済み（Buster 時代から） |
| 旧実装 | `adphone_ble_server.py`, `adphone_ble_server_bluezero.py`, `pi1_bridge.py`, `lpwa/ble/`（`/dev/ttyAMA0`）, `lpwa/node_mesh.py`（v1） | 残置。本番経路ではない |
| HaLow | `halow/README.md`（BC-11AH-A2 の AP–STA 1 対 1 手順。Bullseye 32-bit、SPI0/CS0、IRQ=GPIO5） | 手順書のみ。ADREN ソフトとの統合なし |

### 3.2 アプリ側（`ReactNative/my-app/`, branch `develop`）

- Expo ~53 / React Native 0.79.6 / `react-native-ble-plx` ^3.5.0 / `expo-location` / `expo-sqlite` / Firebase 12（`package.json`）
- BLE: `lib/ble2.ts`（デバイス名 "Adphone" / "ADREN" を探す、Android は MTU 247 要求、再接続上限あり）、`lib/bleProtocol.ts`（Pi の `bleproto.py` と相互に組み立て可能と ROUTING_PLAN に記載）
- オフライン保存: LPWA チャットは AsyncStorage（`contexts/LpwaChatContext.tsx`）、防災データは SQLite（`lib/db.ts`）
- オンライン時: Firebase（チャット・プロフィール）。**Firebase の経路はノード（Pi）を通らない**
- 位置情報: スマホの GPS（`expo-location`）

### 3.3 当初の前提との照合

| 過去に挙がっていた構成 | 調査結果 |
|---|---|
| Raspberry Pi 4B | ⭕ 事実（コード・BOM・購入依頼で一致） |
| Raspbian Buster / armv7l | ⚠️ **過去の構成。** 初期設定メモは Buster armhf だが、現在は Python 3.13 の Raspberry Pi OS へ移行済みという記録がある。各台の現状は要確認 |
| L76X GPS | ❌ **リポジトリに L76X の記述はない。** BOM にあるのは L76K（Waveshare 23721）で、それも購入予定の段階。ノード側の GPS コードはない |
| `adphone-ble.service` | ❌ 見つからない。現在の自動起動は `adphone-bridge.service`（`lpwa/lpwa.sh` が生成） |
| ESP32 系デバイスとの BLE 接続 | ❌ 実装なし。ESP32 は量産時の演算候補として計画書に出てくるだけ |
| React Native / Expo アプリ | ⭕ 事実 |
| Firebase チャット | ⭕ 事実（オンライン時のみ） |
| オフライン時の SQLite 保存 | ⭕ アプリ（`bousai.db`）と Pi（`store.db`）の両方にある。アプリの LPWA チャットは AsyncStorage |
| Pi とスマホの通信 | ⭕ BLE v2 |
| LoRa/LPWA ノード構想 | ⭕ 実装済み（v2 メッシュ）。ただし実機の多台数・屋外試験は未実施 |

---

## 4. 現状のハードウェア構成図

点線は「コード上は前提になっているが、現物で接続を確認していない」経路。

```mermaid
flowchart LR
  subgraph PHONE["スマートフォン（Android / iOS）"]
    APP["ADREN アプリ<br/>Expo / ble-plx<br/>AsyncStorage・SQLite"]
    PGPS["スマホ内蔵 GPS<br/>expo-location"]
    PGPS --> APP
  end

  subgraph NODE["ADREN ノード（試作）"]
    BAT["市販モバイルバッテリー<br/>型番・容量 未確認"]
    PI["Raspberry Pi 4B 4GB<br/>OS 版 未統一（要確認）<br/>microSD"]
    BT["内蔵 Bluetooth（BLE）"]
    E220["E220-900T22S(JP)<br/>R2 か未確認<br/>実装形態 未確認（HAT/EV2/直結）"]
    ANT["920MHz アンテナ<br/>型番 未確認"]
    GPSM["L76K GNSS<br/>（購入予定・未接続）"]
    BAT -- "USB-C 5V（電流・電圧 未計測）" --> PI
    PI --- BT
    PI -- "UART /dev/ttyS0 9600bps<br/>GPIO14/15" --> E220
    PI -. "M0/M1: GND 直結 or GPIO5/6（食い違い）<br/>AUX: GPIO25?（未確認）" .- E220
    PI -. "5V（Pin 4）給電（未確認）" .- E220
    E220 --- ANT
    PI -. "未実装" .- GPSM
  end

  OTHER["別拠点のノード<br/>（同構成）"]
  APP <-- "BLE GATT（v2）" --> BT
  ANT <-- "LoRa 920MHz<br/>到達距離 未測定" --> OTHER
  APP -. "オンライン時のみ Firebase<br/>（ノードを通らない）" .- CLOUD["Firebase"]
```

---

## 5. データフロー（スマホ A → ノード A → ノード B → スマホ B）

```mermaid
sequenceDiagram
  autonumber
  participant SA as スマホA（ble2.ts）
  participant NA as ノードA（bridge＋gateway）
  participant DA as ノードA store.db
  participant RA as ノードA ReliableRouter＋E220
  participant RB as ノードB E220＋Router
  participant DB as ノードB store.db
  participant SB as スマホB

  SA->>NA: BLE 接続 → HELLO（client_id, 最後に受け取った連番）
  NA-->>SA: INFO（ノードアドレス, last_seq）＋取りこぼし分
  SA->>NA: TX Write: MSG（宛先・本文, 180B チャンク）
  NA->>DA: 送信箱に記録（受付）
  NA-->>SA: STATUS（受付 / 鍵待ち）
  NA->>RA: 暗号化（ユニキャスト X25519+AES-GCM / 全体 グループ鍵+Ed25519）
  RA->>RB: LoRa 送信（E220 ヘッダは常に 0xFFFF、宛先は上位ヘッダ）<br/>※途中ノードは管理型フラッディング/DIRECT で中継（実機の多段は未試験）
  RB->>RB: 重複排除・署名検証・復号（自分宛のみ）
  RB-->>RA: ACK（ユニキャスト, 区間/端末間）
  RA->>DA: 状態を更新（送信済み → 届いた／再送待ち）
  NA-->>SA: STATUS 通知（配送状態）
  RB->>DB: 受信箱に保存（連番付与, 24h・500 件）
  alt スマホB が接続中
    RB-->>SB: RX Notify（20ms 間隔のチャンク）
  else 未接続
    SB->>RB: 後で接続 → HELLO（最後の連番）→ 差分（最大 50 件）を受け取る
  end
  Note over RA,DA: 届かないものは送信箱で 5 分〜1 時間おきに最大 24 時間再送（時刻は time.time。RTC なし）
```

---

## 6. 製品化に効く、コードから読み取れた事実

| # | 事実 | 根拠 | 基板設計への含意 |
|---|---|---|---|
| F1 | E220 は Pi 4 の `/dev/ttyS0`（GPIO14/15 の mini UART）を使う。PL011 は内蔵 Bluetooth が使う | `lora_e220_b.py` L104、Pi 4 の UART 割り当て（公式ドキュメント） | BLE を生かしたまま E220 を mini UART に置く現構成を初号機でも維持する。追加の UART（GNSS）は `uart5`（GPIO12/13）等に割り当てる |
| F2 | HaLow HAT は SPI0（GPIO7-11）と IRQ=GPIO5 を使う。E220 設定スクリプトも GPIO5 を M0 に使う | `halow/README.md` §2-2、`config_code/mode3_2.py` | 将来 HaLow と LoRa を同じ Pi に載せると GPIO5 が衝突する。基板では M0 の割り当てを切り替えられるようにする |
| F3 | 保持期限・再送間隔を壁時計で判定 | `ROUTING_PLAN.md` Phase 5 実装メモ、`mesh/store.py` | Pi 4 に RTC がない。オフライン運用では電源断で時刻が狂うため、RTC（＋バックアップ電源）を基板に載せる |
| F4 | SQLite に都度 commit。電源断の対策なし | `mesh/store.py` L95-100 | 停電検知入力を基板に用意し、ソフト側で安全停止・読み取り専用ルートなどを検討する |
| F5 | 送信予算 360 秒/時は仮の値 | `setting.ini.example`, `mesh/config.py` | 基板の問題ではないが、電波法・ARIB の確認は製品化の前提（open_questions） |
| F6 | 受信フレームを 0.2 秒の無音で区切る（AUX 未使用） | `lora_e220_b.py`、`ROUTING_PLAN.md` 課題 9 | AUX を GPIO に配線すれば送信完了・受信の境界を取れる（ソフト改修は別途） |
| F7 | 電源・温度・throttling の監視コードがない | `git grep`（vcgencmd / throttl / voltage 該当なし） | 基板に電流・電圧センサ（I2C）を載せ、まず「測れる」状態にする |
| F8 | ノード側 GPS なし。投稿の位置はスマホ由来 | §2 の GPS 行 | GNSS は初号機では「差せる口」だけ。必須部品にしない |

---

## 7. 未確認事項（詳細は [open_questions.md](open_questions.md)）

- 各ノードの OS リリース・カーネル・`config.txt`（`enable_uart`、`dtoverlay`）の実設定
- E220 の実装形態（DTH-RPLR 系 HAT / EV2 / 直結）、R2 か、M0/M1/AUX の配線、使用アンテナの型番
- モバイルバッテリーの型番・容量・出力・パススルー可否
- Pi 4 ＋ E220 の消費電流（待機・LoRa 受信・送信・起動時・BLE 複数接続時）
- 11 月実証で使う筐体と設置環境（屋外・直射日光）
- E220 の工事設計認証の番号と、認証に含まれるアンテナ
- ARIB STD-T108 に基づく送信時間の上限と E220 の設定の対応
