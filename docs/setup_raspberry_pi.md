# Raspberry Pi セットアップ手順（BLE-LPWA ブリッジ v2）

新しい Raspberry Pi を、スマホ（BLE）と LoRa（E220-900JP）をつなぐノードにするまでの手順。
電源を入れるだけでブリッジが起動し、スマホから「Adphone-<node_name>」（例: Adphone-pi1）として接続できる状態にする。

- 対象のプログラム: ブランチ `feature/routing-phase1`（[PR #1](https://github.com/kmytomoki/adphone-pi/pull/1)）
- 設計: [ROUTING_PLAN.md](../ROUTING_PLAN.md)
- 2026-10 に Raspberry Pi 4（Raspberry Pi OS / Python 3.13）2 台で、再起動後のスマホ接続と、ラズパイ同士の LoRa 通信まで確認した手順

```
ラズパイ上の配置（リポジトリの構成のまま）
~/adren/
  ble_final_version/      BLE ブリッジ本体（.venv もここに作る）
  lpwa/                   LoRa ドライバ・メッシュ（mesh/）・テスト・lpwa.sh
    config_code/
      setting.ini         ノードごとの設定（手で作る。配布物には入っていない）
      state/              鍵・NodeDB・蓄積の DB（初回起動で自動で作られる）
```

---

## 0. 必要なもの

| もの | 備考 |
|---|---|
| Raspberry Pi 4 | 1 台目で確認済み。Pi 5 は未確認 |
| microSD カード | OS を書き込む |
| E220-900JP | 下の配線でつなぐ |
| PC | Raspberry Pi Imager・`scp` を使う（Windows の PowerShell に入っている） |
| スマホ | アプリの `feature/ble-v2` を EAS の preview ビルドで入れたもの（`develop` のビルドは BLE がスタブで接続できない） |

E220-900JP の配線（`lpwa/lora_e220_b.py` の冒頭と同じ）:

| E220 | Raspberry Pi |
|---|---|
| VCC | Pin 4（5V） |
| GND | Pin 6（GND） |
| TXD | Pin 10（RXD / GPIO15）※クロス |
| RXD | Pin 8（TXD / GPIO14）※クロス |
| M0 | Pin 29（GPIO5） |
| M1 | Pin 31（GPIO6） |
| AUX | つながなくてよい |

M0/M1 で E220 の動作モードが決まる（M0=0, M1=0 が通常モード、両方 1 が設定モード）。
**GPIO6 は起動直後に内部のプルアップで High になるため、何もしないと E220 が WOR 受信モード（M0=0, M1=1）のままになり、
普通の電波を送受信しない。** 手順 2 で、起動時から GPIO5/6 を Low にする設定を入れる。

---

## 1. OS を書き込む

Raspberry Pi Imager で **Raspberry Pi OS（64-bit）** を書き込む。

- **古い OS（Raspbian 10 buster など）は使えない。** Python 3.7 では新しいプログラム（Python 3.8 以降の機能を使う）も BLE のライブラリ（`bleak` は 3.8 以上）も動かない
- 書き込む前の設定（「設定を編集」）:
  - ホスト名: ノードごとに変える（例 `adren-pi1`、`adren-pi2`）。全部 `raspberrypi` だとどれに入っているか分からなくなる
  - ユーザー名 `pi`、パスワードは任意
  - SSH を有効にする、Wi-Fi（作業用のテザリングなど）を設定する

ホスト名は後からでも変えられる（プログラムの動作には関係しない）:

```bash
sudo raspi-config nonint do_hostname adren-pi2 && sudo reboot
```

---

## 2. シリアルポート・E220 のモード・Bluetooth を設定する

初期状態では、次の 3 つがそろっていない。どれが欠けてもブリッジは動かない。

- **シリアルポート（UART）が無効**で `/dev/ttyS0` がない
- **E220 の M1（GPIO6）が High** で、E220 が通常モードにならない（0 章の配線の注意）
- **Bluetooth がソフトウェアでブロック**されていることがある

```bash
sudo raspi-config nonint do_serial_cons 1 && sudo raspi-config nonint do_serial_hw 0
```
```bash
echo "gpio=5,6=op,dl" | sudo tee -a /boot/firmware/config.txt
```
```bash
sudo rfkill unblock bluetooth && sudo reboot
```

- 1 行目: シリアル経由のログインシェルは無効、シリアルポートのハードウェアは有効
- 2 行目: 起動のごく初期にファームウェアが GPIO5/6 を Low の出力にする（E220 を通常モードにする）。
  `lpwa.sh`（bridge・mesh・自動起動のサービス）も起動前に `pinctrl` で Low にするが、
  手動で `mesh_node.py` などを動かすときのためにも入れておく

`do_serial_cons: not found` と出る場合は raspi-config が古い。メニューで設定する:
`sudo raspi-config` →「Interface Options」→「Serial Port」→ ログインシェル「いいえ」→ ハードウェア「はい」。
その後 `sudo rfkill unblock bluetooth && sudo reboot`。

再起動後の確認:

```bash
ls -l /dev/serial0 /dev/ttyS0; grep -nE "enable_uart|gpio=5,6" /boot/firmware/config.txt; pinctrl get 5,6; bluetoothctl show | grep Powered; rfkill list bluetooth
```

| 項目 | こうなっていれば OK |
|---|---|
| シリアル | `/dev/serial0 -> ttyS0` と `/dev/ttyS0` がある |
| config.txt | `enable_uart=1` と `gpio=5,6=op,dl` がある |
| E220 のモード | `pinctrl get 5,6` が 2 本とも `op … lo` |
| Bluetooth | `Powered: yes`、`Soft blocked: no` |

`Powered: no` のままなら `bluetoothctl power on`。

---

## 3. 配布物（tar.gz）を作る（PC で）

**`lpwa` フォルダをそのまま `scp -r` で送らないこと。** 中に PC 用の `config_code/setting.ini`（ラズパイの設定を上書きする）と
古い `.venv`（約 170MB）がある。git で管理しているファイルだけを 1 つにまとめて送る。

```powershell
cd C:\Users\PC2202\adphone\Raspberry
```
```powershell
git -c core.autocrlf=false archive --format=tar.gz --prefix=adren/ -o ..\adren-pi.tar.gz feature/routing-phase1 -- ble_final_version lpwa ROUTING_PLAN.md README.md .gitattributes
```

- **`-c core.autocrlf=false` を必ず付ける。** 付けないと Windows の git が改行を CRLF に変えて書き出し、
  ラズパイで `lpwa.sh` が `$'\r': command not found` になって動かない
- 別のブランチの内容を入れたいときは `feature/routing-phase1` をそのブランチ名（または `HEAD`）にする

---

## 4. 転送・展開・ライブラリ

PC から送る（`<IP>` はそのラズパイの IP）:

```powershell
scp C:\Users\PC2202\adphone\adren-pi.tar.gz pi@<IP>:~/
```

ラズパイで展開し、ブリッジ用の Python 環境を作る:

```bash
tar -xzf ~/adren-pi.tar.gz -C ~ && cd ~/adren/ble_final_version && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

- `requirements.txt` には `dbus-python` を入れていない（旧実装だけが使い、ビルドに `libdbus-1-dev` が要って失敗するため）。
  BLE は bless が `dbus-next` で BlueZ とやり取りする
- 実行権限は配布物に入っている。古い配布物で `Permission denied` になったら `chmod +x ~/adren/lpwa/lpwa.sh ~/adren/ble_final_version/ble_reset.sh`

---

## 5. setting.ini を作る

ラズパイの `~/adren/lpwa/config_code/setting.ini`。**PC の `Raspberry/lpwa/config_code/setting.ini` を編集してもラズパイには反映されない**
（PC 用のファイルで配布物にも入っていない。中身も古い）。

**2 台目以降は、動いているノードの setting.ini をコピーして `own_address` と `node_name` だけ変えるのが確実。**

```powershell
scp pi@<1台目のIP>:~/adren/lpwa/config_code/setting.ini C:\Users\PC2202\adphone\setting-pi1.ini
```
```powershell
scp C:\Users\PC2202\adphone\setting-pi1.ini pi@<新しいノードのIP>:~/adren/lpwa/config_code/setting.ini
```
```bash
nano ~/adren/lpwa/config_code/setting.ini
```

1 台目は `lpwa/config_code/setting.ini.example` をもとに作る。

### 書き方の決まり

- **値の後ろにコメントを書かない**（`own_address=1  # …` は不可）。`lpwa.sh` と E220 の設定ツールがコメントごと値として読み、
  ブリッジの起動に失敗する。コメントは `#` で始まる独立した行に書く

### ノードごとに決める値

| キー | 値 | 備考 |
|---|---|---|
| `own_address` | ノードごとに別の番号（1, 2, 3…） | 全台が同じだと互いのメッセージを重複として捨てる |
| `node_name` | 任意（例 `避難所A`） | UTF-8 で 16 バイトまで。スマホのノード一覧と、ノードを探す画面（BLE の広告名）に出る |
| `role` | `CLIENT`（既定）/ `ROUTER` / `CLIENT_MUTE` | 見通しのよい固定局は `ROUTER` |

### 全台で同じにする値

| キー | 値 | 備考 |
|---|---|---|
| `group_key_hex` | 64 桁の 16 進数 | **1 台で 1 回だけ作り、全台に同じ値を入れる**: `python3 -c "import os;print(os.urandom(32).hex())"`。空だとチャット・災害投稿（全体宛て）を送れない |
| `group_key_id` | `0` | 鍵を作り直したら全台で上げる |
| `sf` / `bw` / `own_channel` など無線の値 | 既存のノードに合わせる | E220 の設定と合っている必要がある（下の「未解決」参照） |
| `routing` | `routed`（既定） | `flood` にすると送信数は減るが ACK・配送確認がない |
| `hop_limit` | `3` | 最大 4 ホップ先まで届く。最大 10（8 以上は全ノードを新しい版にしてから） |

**`config_code/state/` は絶対にコピーしない。** 中身はノードごとの秘密鍵で、初回起動時に自動で作られる。

---

## 6. テスト

```bash
cd ~/adren/lpwa && ./lpwa.sh test
```

`Ran 91 tests … OK` と、`adhoc.py` / `adhoc_crypto.py` のテストの「全テスト通過」が出れば OK。
（テストはシリアル・BLE を使わないので、E220 やスマホがなくても通る）

自動起動のサービスが動いているときは、先に `./lpwa.sh service stop`。

---

## 7. 電源 ON で自動起動させる

```bash
cd ~/adren/lpwa && ./lpwa.sh service install
```

systemd のサービス `adphone-bridge` を登録し、その場で起動する。
起動に失敗しても 10 秒おきに再試行する（起動直後に Bluetooth の準備が間に合わない場合など）。

| したいこと | コマンド（`~/adren/lpwa` で） |
|---|---|
| ログを見る | `./lpwa.sh service log`（Ctrl+C で表示だけ終わる） |
| 状態 | `./lpwa.sh service status` |
| 止める・動かす | `./lpwa.sh service stop` / `./lpwa.sh service start` |
| setting.ini を変えた後 | `./lpwa.sh service restart` |
| 自動起動をやめる | `./lpwa.sh service disable`（登録ごと消すなら `uninstall`） |
| 手動で起動して様子を見る | `./lpwa.sh service stop` してから `./lpwa.sh bridge` |

サービスが動いている間に `./lpwa.sh bridge` を実行すると、BLE とシリアルを取り合わないよう止めるよう案内して終わる。

---

## 8. 動作確認

1. `sudo reboot` して、SSH で何もしなくてもブリッジが起動していること
2. `./lpwa.sh service log` に次が出ていること

   ```
   [INIT] v2 メッシュ  self=0x0001  役割=CLIENT  経路=routed  …  グループ鍵=あり
   BLEサーバー起動: name=Adphone-pi1
   LPWA統合モード (v2 メッシュ) で起動
   [LoRa Send] 144 bytes …      ← 起動時の ANNOUNCE（公開鍵の通知）
   ```
3. スマホのアプリの BLE テスト画面でスキャンし「ADRENノード pi1」に接続できること
   （ログに `[CONNECT]`・`接続台数通知: 1 台`、アプリに「中継局 1 — 経路: routed / グループ鍵: あり」）
4. LPWA チャットで送ると、メッセージの下に「送信しました」

### 2 台以上のとき

- それぞれのログに相手の `[MESH] ピア 0x0002 …` が出れば、互いの電波を受け取れている
  （ANNOUNCE は起動から最大 60 秒に散らして送るので少し待つ）
- チャット（全体宛て）で「近くの局が中継しました」、テスト画面で宛先に相手の `own_address` を入れて送ると「相手に届きました」

ピアが出ない場合は、まず `pinctrl get 5,6` が 2 本とも `lo` か確かめる（E220 が通常モードか）。
それでも出なければ、E220 本体の設定を 2 台で比べる（11 章）。

### ラズパイ同士の通信テスト（SSH だけで。アプリを使わない）

`mesh_node.py`（対話式のメッシュノード）で、キーボードから送って相手の画面で受信を確かめる。
設定（setting.ini）と鍵（state/）はブリッジと同じものを使う。ブリッジと同時には動かせない（シリアルを取り合う）。

1. 両方のラズパイで、ブリッジを止めてから起動する
   ```bash
   cd ~/adren/lpwa && ./lpwa.sh service stop && sudo ../ble_final_version/.venv/bin/python mesh_node.py
   ```
2. 最大 60 秒で、互いの画面に `[PEER ] 0x0002 CLIENT pi2（指紋 …）` が出る（待てなければ `announce` と入力）
3. 1 台目で入力して確かめる

   | 入力 | 2 台目に出るもの | 1 台目に出るもの |
   |---|---|---|
   | `2 こんにちは` | `[RECV ] 0x0001 → 自分（1 ホップ）: こんにちは` | `[届いた] → 0x0002 …` |
   | `all テスト` | `[RECV ] 0x0001 → 全体（1 ホップ）: テスト` | なし（全体宛ては ACK がない） |
   | `nodes` / `route 2` / `stats` | — | ノード一覧 / 経路 / 送受信の回数 |

   自分の ANNOUNCE が相手に中継されて `[LoRa Recv] 150 bytes …` として戻ってくるのは正常（重複として捨てる）
4. 終わったら `quit` して `./lpwa.sh service start`

シリアルの生データを直接見るとき（プログラムを通さずに、電波が届いているかだけ確かめる）:

```bash
sudo stty -F /dev/ttyS0 9600 raw -echo && sudo timeout 60 cat /dev/ttyS0 | od -An -tx1
```

（`xxd` は新しい OS に入っていないので `od` を使う。相手のフレームの先頭は `41 44`）

---

## 9. プログラムを更新するとき

1. PC で配布物を作り直す（手順 3）
2. `scp` で送り、`tar -xzf ~/adren-pi.tar.gz -C ~` で展開する。
   **setting.ini・`.venv`・`state/` は配布物に入っていないので、そのまま残る**
3. `requirements.txt` が変わったときだけ `cd ~/adren/ble_final_version && .venv/bin/pip install -r requirements.txt`
4. `cd ~/adren/lpwa && ./lpwa.sh service restart`

**v1 と v2 は互いに通信できない。** 方式を変える更新は全ノードを同時に行う。

---

## 10. つまずいたところと対処

| 症状 | 原因 | 対処 |
|---|---|---|
| `lpwa.sh: line 45: $'\r': command not found` / `cannot execute: required file not found` | 配布物の改行が CRLF | 手順 3 の `-c core.autocrlf=false` で作り直す。その場では `sed -i 's/\r$//' ~/adren/lpwa/lpwa.sh` |
| `./lpwa.sh: Permission denied` | 実行権限がない（古い配布物） | `chmod +x ~/adren/lpwa/lpwa.sh ~/adren/ble_final_version/ble_reset.sh` |
| pip で `Dependency "dbus-1" not found` | 古い `requirements.txt` の `dbus-python` | 新しい配布物を使う。または `.venv/bin/pip install pyserial hexdump "bless==0.3.0" "bleak>=0.22.0" "dbus-next>=0.2.3" cryptography` |
| `could not open port /dev/ttyS0` | UART が無効 | 手順 2 |
| `Failed to register advertisement` / `BLE サーバーを起動できません` | Bluetooth がブロック・電源オフ | 手順 2 の `rfkill unblock`、`bluetoothctl power on`。続くときだけ `sudo bash ~/adren/ble_final_version/ble_reset.sh`（毎回実行するとペアリングの不一致を起こすので常用しない） |
| `do_serial_cons: not found` | raspi-config が古い | 手順 2 のメニューで設定。そもそも OS が古い（buster など）なら手順 1 から入れ直す |
| `group_key_hex が未設定` の警告 | setting.ini に鍵がない | 手順 5。全台同じ値 |
| ログに `0x000N が登録済みと違う鍵で名乗っています` | ノード N の OS を入れ直した・state/ を消した（鍵が作り直された） | ノード N を入れ替えたのが正しければ、ほかの各ノードで `cd ~/adren/lpwa && sudo ../ble_final_version/.venv/bin/python -m mesh.nodedb config_code/state/nodedb.json forget N` → `./lpwa.sh service restart`（state/ はサービスが root で作るので sudo が要る） |
| 2 台ともまったく受信しない（`[LoRa Recv]` も `[DROP-FRAME]` も出ない） | E220 が通常モードでない（GPIO6 がプルアップで High） | `pinctrl get 5,6` を確認。`pinctrl set 5 op dl && pinctrl set 6 op dl`、恒久的には手順 2 の `gpio=5,6=op,dl` |
| `E220 を通常モードにできませんでした` の警告 | `pinctrl` がない古い OS で、wiringpi もない | 手順 1 から新しい OS を入れる。または手順 2 の `gpio=5,6=op,dl` を入れる |
| `config_cui.py --list` が `not enough values to unpack` | E220 が設定モードでない、または TXD/RXD の配線 | 11 章の手順で M0/M1 を High にしてから読む。それでも空なら配線（クロス接続）・電源 |

---

## 11. E220 本体の設定を読む・書く

プログラムは E220 本体が次の設定になっている前提で動く（setting.ini の値と同じ）。
2026-10 に確認した 2 台はどちらもこの設定だった（アドレスだけ 0x0000 / 0x0001 で違うが、全体宛て 0xFFFF で送るので影響しない）。

| 項目 | 値 |
|---|---|
| UART | 9600bps |
| Air Data Rate | SF 7, BW 125kHz |
| Sub Packet Size | 200bytes |
| Transmitting Power | 13dBm |
| CH | 0（920.6MHz） |
| RSSI Byte | Enable |
| Transmission Method | Fixed transmission mode |

読み出し（設定モード = M0/M1 を High にしてから。終わったら必ず Low に戻す）:

```bash
cd ~/adren/lpwa && ./lpwa.sh service stop
```
```bash
pinctrl set 5 op dh && pinctrl set 6 op dh && cd ~/adren/lpwa/config_code && sudo ../../ble_final_version/.venv/bin/python config_cui.py /dev/ttyS0 --list
```
```bash
pinctrl set 5 op dl && pinctrl set 6 op dl
```

setting.ini の値を書き込むとき（新しい E220 を使うとき、または読み出した設定がほかのノードと違うとき）:

```bash
cd ~/adren/lpwa && ./lpwa.sh service stop && ./lpwa.sh config
```

設定モードへの切り替え・`config_cui.py --apply`・書き込んだ設定の表示・通常モードへの復帰をまとめて行う
（setting.ini の `own_address` が E220 のアドレスにもなる）。終わったら `./lpwa.sh service start`。

---

## 未解決（要確認）

- 送信予算の上限 `airtime_budget_sec`（既定 360 秒/時）は仮の値。E220-900JP の設定と ARIB STD-T108 の区分で決める
