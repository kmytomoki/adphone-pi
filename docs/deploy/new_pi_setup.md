# ラズパイの初回セットアップ手順（メンバー用）

> **今は [setup_guide.md](setup_guide.md)（1 枚）を使う。** このファイルは、`setup` が使えないときの予備と、これまでの記録として残している。

まだ ADREN が入っていない Raspberry Pi 4 を、ノードとして動かすまでの手順です。

- 入れる版: `feature/drill-meter-presence`（f4bac0f）
- この版は**実機での確認がまだ済んでいません**。書いてあるとおりにならなければ、そこで止めて担当者に連絡してください

## 始める前に

### 受け取るもの

| もの | 確かめること |
|---|---|
| `adren-pi-drill.tar.gz` | 2026-11-24 に作り直したもの（手順 2 で確かめます） |
| 担当する Pi の番号 | 例: pi7 なら番号は **7**。ほかの人と重ならないこと |
| pi1 の IP アドレスと `pi` のパスワード | setting.ini を写すのに使います |
| L76K（GNSS）の有無 | 付いていなければ、GNSS の手順は飛ばします |

以下の `N` は担当する番号（pi7 なら 7）、`<piNのIP>`・`<pi1のIP>` は IP アドレスに置き換えます。Pi の IP アドレスは、その Pi で `hostname -I` を打つと出ます。

### 守ること

- **コマンドは枠 1 つずつ貼り、結果を見てから次へ進む。** まとめて貼ると、パスワードの入力待ちのときに次の行がのみ込まれます
- **setting.ini の中身をチャットに貼らない・送らない。** 全台で共通のグループ鍵（秘密）が入っています。`./lpwa.sh status` の結果にも鍵の一部が出るので貼らないでください
- **ほかの Pi の `state/` フォルダを写さない。** Pi ごとの秘密の鍵が入っています
- **ほかの Pi の SD カードを丸ごと写さない。** 鍵が同じになってしまいます

### この手順でよいか確かめる

SSH で Pi に入り、打ちます。

```bash
ls ~/adren/lpwa/config_code/setting.ini
```

- `No such file or directory` → **この手順を使います**
- ファイル名が出た → すでに設定されています。**ここで止めて、更新用の手順を担当者に聞いてください**

## 1. OS を用意する

すでに Raspberry Pi OS が入っていて SSH でつながるなら、次を確かめて手順 2 へ進みます。

```bash
python3 --version; uname -m
```

`Python 3.11` 以上で、`aarch64` と出れば使えます。どちらかが違うときは、OS を入れ直します。

入れ直すときは、Raspberry Pi Imager で **Raspberry Pi OS（64-bit）** を書き込み、書き込む前の設定で次のようにします。**SD カードの中身は消えます。** 必要なものが残っていないか、先に担当者に確かめてください。

| 項目 | 値 |
|---|---|
| ホスト名 | `adren-piN` |
| ユーザー名 | `pi` |
| SSH | 有効 |
| Wi-Fi | 作業で使うもの |

## 2. 配布物を送る

PC で打ちます（`<保存した場所>` は、受け取ったファイルの場所）。

```powershell
scp <保存した場所>\adren-pi-drill.tar.gz pi@<piNのIP>:~/
```

Pi に入って、正しいファイルか確かめます。

```bash
sha256sum ~/adren-pi-drill.tar.gz | cut -c1-12
```

**`d6a25da7d424`** と出れば正しいファイルです。違うときは古いファイルなので、担当者からもらい直してください。

## 3. 展開する

```bash
tar -xzf ~/adren-pi-drill.tar.gz -C ~
```

```bash
grep -c e220_mode ~/adren/lpwa/lpwa.sh
```

**8** と出れば展開できています。

## 4. シリアル・E220・Bluetooth を有効にする

シリアルポートを有効にします。

```bash
sudo raspi-config nonint do_serial_cons 1
```

```bash
sudo raspi-config nonint do_serial_hw 0
```

E220（LoRa）を通常モードにする設定を入れます。**これがないと、エラーが出ないまま送受信できません。**

```bash
grep -q '^gpio=5,6=op,dl' /boot/firmware/config.txt || echo 'gpio=5,6=op,dl' | sudo tee -a /boot/firmware/config.txt
```

**L76K が付いている Pi だけ**、次も入れます。

```bash
grep -q '^dtoverlay=uart5' /boot/firmware/config.txt || echo 'dtoverlay=uart5' | sudo tee -a /boot/firmware/config.txt
```

Bluetooth を使えるようにして、再起動します。

```bash
sudo rfkill unblock bluetooth
```

```bash
sudo reboot
```

1 分ほど待って入り直し、確かめます。

```bash
ls -l /dev/ttyS0; pinctrl get 5,6; bluetoothctl show | grep Powered; ls /dev/ttyAMA*
```

| 見るところ | こうなっていれば OK |
|---|---|
| シリアル | `/dev/ttyS0` が出る |
| E220 | `pinctrl` の 2 行とも `lo` |
| Bluetooth | `Powered: yes`（`no` なら `bluetoothctl power on`） |
| GNSS | L76K がある Pi だけ、`/dev/ttyAMA5` などが出る。**名前を控えておく**。L76K がなければ `No such file or directory` でよい |

## 5. ライブラリを入れる

インターネットにつながっている必要があります。数分かかります。

```bash
cd ~/adren/ble_final_version && python3 -m venv .venv
```

```bash
cd ~/adren/ble_final_version && .venv/bin/pip install -r requirements.txt
```

```bash
cd ~/adren/ble_final_version && .venv/bin/python -c "import bless, bleak, serial, cryptography; print('OK')"
```

**`OK`** と出れば入っています。

## 6. setting.ini を作る

pi1 から直接写します（pi1 と同じネットワークにいる必要があります）。

```bash
scp pi@<pi1のIP>:~/adren/lpwa/config_code/setting.ini ~/adren/lpwa/config_code/
```

初めてつなぐときは `yes` と打ち、pi1 のパスワードを入れます。つながらないときは、担当者に相談してください（チャットで setting.ini をもらわない）。

```bash
nano ~/adren/lpwa/config_code/setting.ini
```

**次の項目だけ**変えます。ほかはさわりません。

| 項目 | 値 |
|---|---|
| `own_address` | `N`（pi7 なら `7`） |
| `node_name` | `piN`（pi7 なら `pi7`） |
| `msg_dedup` | `off`（全台が新しくなったら、担当者の合図で `on` にします） |
| `[GNSS]` の `port` | L76K があれば手順 4 で控えた名前（例 `/dev/ttyAMA5`）。なければ何も書かない（`port=`） |

- 値の後ろに空白やコメント（`# …`）を書かないでください
- 保存は Ctrl+O → Enter、終了は Ctrl+X です

確かめます（鍵は出ません）。

```bash
grep -E '^(own_address|node_name|sf|bw|own_channel|group_key_id|msg_dedup|resend_on_recovery|port)=' ~/adren/lpwa/config_code/setting.ini
```

`own_address`・`node_name` が自分の番号になっていて、`sf=9`・`bw=125`・`own_channel=0`・`group_key_id=0` なら OK です。**`sf` が 9 でなければ、nano で `sf=9` に直します**（全台で SF9 を使います）。

グループ鍵が同じかどうかを、次の 8 文字で確かめます。

```bash
grep '^group_key_hex=' ~/adren/lpwa/config_code/setting.ini | tr -d '[:space:]' | sha256sum | cut -c1-8
```

出た 8 文字を担当者に伝え、pi1 と同じか見てもらいます（この 8 文字は鍵ではないので、送ってかまいません）。

## 7. E220 の設定を確かめる

サービスを登録済みのとき（やり直しのとき）は、先に `~/adren/lpwa/lpwa.sh service stop` で止めます。

設定モードに切り替えます。

```bash
pinctrl set 5 op dh && pinctrl set 6 op dh
```

```bash
cd ~/adren/lpwa/config_code && sudo timeout 20 ../../ble_final_version/.venv/bin/python config_cui.py /dev/ttyS0 --list
```

**結果がどうであっても、必ず通常モードに戻します。**

```bash
pinctrl set 5 op dl && pinctrl set 6 op dl
```

「現在の設定一覧」が次と同じか見ます。`Address` は違っていてかまいません。

| 項目 | 値 |
|---|---|
| UART | 9600bps |
| Air Data Rate | **SF 9**、BW 125kHz（出荷時などで SF 7 のときは、下の手順で書き込みます） |
| Sub Packet Size | 200bytes |
| Transmitting Power | 13dBm |
| CH | 0（920.6MHz） |
| RSSI Byte | Enable |
| Transmission Method | Fixed transmission mode |

新しい E220 は、`CH : 15`・`Transparent transmission mode`・`Transmitting Power : Unavailable`・`RSSI Byte : Disable` のような未設定の値になっていることがあります。**チャンネルが違うとまったく通じないので、必ず書き込みます。**

**全部同じなら、手順 8 へ進みます。** 1 つでも違うときは、次の 3 つを順に打って書き込みます。

```bash
pinctrl set 5 op dh && pinctrl set 6 op dh
```

```bash
cd ~/adren/lpwa/config_code && sudo timeout 20 ../../ble_final_version/.venv/bin/python config_cui.py /dev/ttyS0 --apply
```

```bash
pinctrl set 5 op dl && pinctrl set 6 op dl
```

書き込んだら、この手順の最初からもう一度確かめます。Command Response が空（`[]`）のときは、`sudo poweroff` のあと電源ケーブルを抜き、10 秒待って入れ直してください（`reboot` では E220 の電源が切れません）。それでも空なら、配線を確かめてください（最後の表）。

## 8. 自動起動に登録する

手順 5 の `OK` を確かめてから打ちます（`.venv` がないまま登録すると起動しません）。

```bash
cd ~/adren/lpwa && ./lpwa.sh service install
```

```bash
cd ~/adren/lpwa && ./lpwa.sh service log
```

次が出れば起動しています（Ctrl+C で表示だけ終わります。サービスは動き続けます）。

- [ ] `[INIT] v2 メッシュ  self=0x000N …  グループ鍵=あり`（pi10 は `0x000A`）
- [ ] `BLEサーバー起動: name=Adphone-piN`
- [ ] `[LoRa Send] …`（1 分ほどの間に出る）
- [ ] L76K がある Pi だけ: `[GNSS] … を開いた`

電源を入れるだけで動くか確かめます。

```bash
sudo reboot
```

入り直して打ちます。

```bash
systemctl is-active adphone-bridge; systemctl cat adphone-bridge | grep pinctrl; pinctrl get 5,6
```

`active`、`pinctrl` の行が 2 つ、GPIO が 2 行とも `lo` なら OK です。`pinctrl` の行が出ないときは、古い配布物です。手順 2 からやり直してください。

## 9. ほかの Pi と話せるか確かめる

pi1 など、動いている Pi の近くで行います。

- [ ] **ログ:** `./lpwa.sh service log` に `[MESH] ピア 0x0001 …` が出る
  - 各 Pi は約 15 分ごとに名乗るので、**最大 17 分ほどかかります**。急ぐときは、pi1 につないだスマホから全体あてに 1 通送ってもらいます
- [ ] **スマホ（実証用のアプリ）でこの Pi につなぐ:** 「ノード接続 → 詳細」に自分の番号が出る
- [ ] **メッシュのノード → 更新:** pi1 が「生きている・◯分前に確認」と出る
- [ ] **全体あてに 1 通送る:** pi1 のスマホに届く。**逆向き（pi1 から）も届く**（グループ鍵の確認になります）
- [ ] **個別あてに 1 通送る:** 「ノード接続 → 詳細 → 送信テスト」の送信先に `1` を入れて送り、「相手に届きました」になる

## 10. 報告する

次の結果を担当者に送ります（鍵は入りません）。

```bash
hostname; grep -E '^(own_address|node_name|msg_dedup|resend_on_recovery|port)=' ~/adren/lpwa/config_code/setting.ini; sudo journalctl -u adphone-bridge -b --no-pager | grep -E 'self=0x|ピア 0x|登録済みと違う鍵' | tail -8; pinctrl get 5,6
```

## 困ったとき

| 症状 | すること |
|---|---|
| `lpwa.sh: No such file or directory` | 展開できていません。手順 3 をやり直す |
| `raspi-config` で `not found` | OS が古い可能性があります。手順 1 |
| `pinctrl: command not found` | OS が古い可能性があります。手順 1 |
| `pip install` が失敗する | インターネットにつながっているか確かめて、もう一度打つ |
| `could not open port /dev/ttyS0` | 手順 4 のシリアルの 2 行をやり直して再起動 |
| `Failed to register advertisement` | `sudo rfkill unblock bluetooth`、`bluetoothctl power on` のあと `./lpwa.sh service restart` |
| `グループ鍵=なし`、`group_key_hex が未設定` | setting.ini を pi1 から写せていません。手順 6 |
| E220 の設定が読めない | 下の配線を確かめる。通常モードに戻す（`pinctrl set 5 op dl && pinctrl set 6 op dl`）のを忘れない |
| `[LoRa Send]` は出るのに通じない、`[LoRa Recv]` がまったく出ない | 下の「電波が通じないとき」 |
| `0x000N が登録済みと違う鍵で名乗っています` | 番号が重なっているか、以前に同じ番号で使った Pi があります。**自分で直さず担当者に連絡** |
| 全体あてだけ届かない | グループ鍵が違います。手順 6 の 8 文字を比べる |

### 電波が通じないとき

**`[LoRa Send]` は、Pi が E220 に渡した記録です。電波が出た証拠ではありません。** 相手の `[LoRa Recv]` で確かめます。次の順に見てください。

1. **E220 のモード:** `pinctrl get 5,6` の 2 行とも `lo` か。`hi` があると、E220 は普通の電波を送受信しません。手順 4 の `gpio=5,6=op,dl` と、手順 8 の `pinctrl` の 2 行を確かめて、再起動します
2. **E220 の SF:** 手順 7 の `--list` で、**相手の Pi も同じく** `SF: 9, BW:125kHz`・`CH : 0` か。違うとまったく通じません（エラーは出ません）。違えば手順 7 の 3 つで書き込みます。確かめる前に `~/adren/lpwa/lpwa.sh service stop`、終わったら `service start` を打ちます
3. **アンテナ、相手の Pi が動いているか**

**アプリの距離テストで SF を変えないでください。** E220 に書き込まれて、電源を切っても残ります（setting.ini は変わりません）。変えてしまったら担当者に知らせてください。

直ったかは、2 台を数 m 離して置き、片方でログを開いたまま、もう片方で `./lpwa.sh service restart` を打って見ます。1 分ほどで `[LoRa Recv]` が出れば、その向きは通っています。逆向きも確かめてください。

### 配線

E220 の配線（Pi 4。HAT を使っているときは、HAT の取り付けを確かめる）:

| E220 | Pi のピン |
|---|---|
| VCC | 4 番（5V） |
| GND | 6 番 |
| TXD | 10 番（GPIO15） |
| RXD | 8 番（GPIO14） |
| M0 | 29 番（GPIO5） |
| M1 | 31 番（GPIO6） |

L76K の配線: Pi の 32 番（GPIO12）→ L76K の RX、Pi の 33 番（GPIO13）← L76K の TX

**配線を変えるときは、必ず Pi の電源を切ってください**（`sudo poweroff`）。**E220 は、アンテナを付けずに送信させないでください。**
