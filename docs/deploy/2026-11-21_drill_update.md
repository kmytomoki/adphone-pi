# 11/21 実証機の更新手順（pi3 以降）

> **今は [setup_guide.md](setup_guide.md)（1 枚）を使う。** このファイルは、`setup` が使えないときの予備と、これまでの記録として残している。

- 対象: pi3 以降の Pi（pi1 は更新・setting.ini の確認済み、pi2 は同じ手順で更新中）
- 入れる版: `feature/drill-meter-presence`（f4bac0f）。配布物は PC の `C:\Users\PC2202\adphone\adren-pi-drill.tar.gz`
- 入る機能: 電波の使用量メーター、ノードの生存の表示、重複の排除（R2）、回復で送り直し（R1）、GNSS の 15 バイト化、E220 を通常モードにする修正（80e7839）
- アプリ: 同じブランチ（e2227f8）からビルドしたもの
- 実機では未確認のまま投入する版。おかしければ「戻す」で 11/20 の版に戻す

**この手順は、すでに ADREN が入っている Pi の更新用。** 先に `ls ~/adren/lpwa/config_code/setting.ini` を打ち、`No such file or directory` なら初回セットアップが要る（UART・E220 のモード・Bluetooth・`.venv`・setting.ini・サービスの登録）。手順は [new_pi_setup.md](new_pi_setup.md)。`/boot/firmware/config.txt` の `gpio=5,6=op,dl` は初回の Pi に必ず入れる。

以下、`N` は Pi の番号（pi3 なら 3）。`<ユーザー名>` と `<piNのIP>` は各 Pi のものに置き換える。

## 0. 先に決めておくこと

| 項目 | 決め方 |
|---|---|
| `own_address` | Pi ごとに重ならない番号（piN なら N） |
| `node_name` | `piN` |
| GNSS（L76K） | つないでいるか。つないでいなければ `[GNSS]` の `port=` は空 |
| R1・R2 | **全台で同じにする**。on にするのは全台をこの版にしてから |

全台で同じにする値:

| 項目 | 値 |
|---|---|
| `sf` / `bw` / `own_channel` | **9** / 125 / 0（SF9 は意図した設定。SF7 の Pi が残っていると通じない） |
| `group_key_hex` | pi1 と同じ（鍵そのものは書かない。手順 5 の 8 文字で比べる） |
| `group_key_id` | 0 |
| `msg_dedup` / `resend_on_recovery` | on / on |

`sf`・`bw`・`own_channel` が違うと、その Pi とは話せない。**setting.ini を変えただけでは E220 本体は変わらない。**「通信できないとき」の B で E220 に書き込む（SF7 で使っていた Pi は必ず行う）。`group_key_hex` だけ違うと、個別あては届くが全体あて（チャット・災害投稿）が届かず、中継もしない。`msg_dedup` は古い版の Pi が混ざると文字化けが出る。

## 1. PC から送る

PowerShell で:

```powershell
scp C:\Users\PC2202\adphone\adren-pi-drill.tar.gz <ユーザー名>@<piNのIP>:~/
```

Pi に入って、新しいファイルか確かめる。**`d6a25da7d424` と出なければ古いファイルなので、送り直す**（配布物を作り直したら、この値も書き換える）。

```bash
sha256sum ~/adren-pi-drill.tar.gz | cut -c1-12
```

## 2. Pi で入れ替える

SSH でログインして:

```bash
./adren/lpwa/lpwa.sh service stop
ls -d ~/adren.bak-1120
sudo cp -a ~/adren ~/adren.bak-1120
sudo ls -l ~/adren.bak-1120/lpwa/config_code/state
tar -xzf ~/adren-pi-drill.tar.gz -C ~
grep -c e220_mode ~/adren/lpwa/lpwa.sh
```

最後に **8** と出れば、新しい版が入っている。

サービスを止め、控えを作り、上書きする。

- **控えは必ず `sudo` で取る。** サービスは root で動くので、`state/` の `identity.key`・`nodedb.json` は root しか読めない（0600）。`sudo` なしでは `Permission denied` になり、**鍵の入っていない控え**ができる
- 2 行目で `No such file or directory` と出れば、まだ控えがない（正常）。**すでにあるときは 3 行目を打たない**（控えの中にもう 1 つ `adren` ができてしまう）
- 4 行目で `identity.key` と `nodedb.json` が並ぶことを確かめてから展開する

`sudo` なしで控えを取ってしまったときは、サービスを止めたまま、鍵を控えに足す（展開した後でもよい。アーカイブに `state/` は入っていないので、鍵は変わっていない）:

```bash
sudo cp -a ~/adren/lpwa/config_code/state ~/adren.bak-1120/lpwa/config_code/
sudo ls -l ~/adren.bak-1120/lpwa/config_code/state
```

setting.ini・`.venv`・`config_code/state/`（鍵・NodeDB・store.db）はアーカイブに入っていないので残る。store.db は起動時に自動で新しい形に移行される（古い版でもそのまま読める）。

## 3. setting.ini を直す

```bash
nano ~/adren/lpwa/config_code/setting.ini
```

`[E220-900JP]` の中（`transport_legacy_fallback=0` のすぐ下など）に 2 行を足す:

```
msg_dedup=on
resend_on_recovery=on
```

- **ファイルの最後に足さない**。最後が `[GNSS]` の中だと、設定として読まれない
- **行の末尾にコメント（`# …`）を書かない**。lpwa.sh がコメントまで値として読む
- `own_address=N`・`node_name=piN` になっているかも、ここで見る

## 4. GNSS（L76K）

### つないでいない場合

`[GNSS]` の `port=` を空にする。これで終わり。

### つないでいる場合

まずデバイスがあるか見る:

```bash
ls /dev/ttyAMA*
```

**`/dev/ttyAMA5` などが出た場合**: `[GNSS]` の `port=` にその名前を書いて、手順 5 へ。

**`No such file or directory` の場合**: GNSS 用の UART（uart5）がまだ有効になっていない。E220 は `/dev/ttyS0`、Bluetooth は内蔵の UART を使っているので、これは故障ではない。

1. setting.ini の `[GNSS]` に先に書いておく（再起動のあとそのまま使えるように）

   ```
   [GNSS]
   port=/dev/ttyAMA5
   baud=9600
   ```

2. uart5 を有効にする。まず、すでに書いてあるかを見る:

   ```bash
   grep -n uart5 /boot/firmware/config.txt
   ```

   何も出なければ、最後に 1 行足す:

   ```bash
   echo 'dtoverlay=uart5' | sudo tee -a /boot/firmware/config.txt
   ```

   - `/boot/firmware/` がない古い OS では `/boot/config.txt`
   - `enable_uart` と Bluetooth の行は触らない（E220 と BLE が使っている）

3. 再起動して確かめる

   ```bash
   sudo reboot
   ```

   起動したら:

   ```bash
   ls /dev/ttyAMA*
   sudo timeout 5 cat /dev/ttyAMA5
   ```

   - `ls` で別の番号が出たら、`port=` をその名前に直して `./adren/lpwa/lpwa.sh service restart`
   - `cat` で `$GNRMC…` や `$GNGGA…` が流れれば、L76K から届いている。何も出なければ配線を見る（Pi の GPIO12 = 32 番ピン → L76K の RX、GPIO13 = 33 番ピン ← L76K の TX）。屋内で測位できなくても行は流れる

再起動に不安があれば、`port=` を空にして GNSS なしで出してよい（GNSS はスマホの GPS を補うだけで、通信には関係しない）。

## 5. 値を確かめる

```bash
grep -E '^(own_address|node_name|sf|bw|own_channel|group_key_id|msg_dedup|resend_on_recovery|port)=' ~/adren/lpwa/config_code/setting.ini
```

手順 0 の表と同じになっていれば OK。グループ鍵は、次の 8 文字が全台で同じかで比べる:

```bash
grep '^group_key_hex=' ~/adren/lpwa/config_code/setting.ini | tr -d '[:space:]' | sha256sum | cut -c1-8
```

## 6. 起動して確かめる

```bash
cd ~/adren/lpwa
./lpwa.sh service install
./lpwa.sh service restart
pinctrl get 5,6
./lpwa.sh service log
```

- `service install` は、起動前に E220 を通常モードにする設定をサービスに入れるため（動いているサービスは再起動されないので `restart` も打つ）。`~/adren/ble_final_version/.venv` があることを先に確かめる（ないとシステムの python3 で登録され、起動に失敗する）
- `pinctrl get 5,6` が 2 本とも `lo` であること。`hi` があると E220 は送受信しない（「通信できないとき」へ）
- `/boot/firmware/config.txt` に `gpio=5,6=op,dl` があることも見る（`grep gpio=5,6 /boot/firmware/config.txt`）

ログに次が出ること（Ctrl+C で抜けても、サービスは止まらない）:

- [ ] `[INIT] v2 メッシュ  self=0x000N …`（N がこの Pi の番号）
- [ ] `[INIT] 重複の排除（msg_dedup）=on  回復で送り直し（resend_on_recovery）=on`
- [ ] GNSS をつないでいれば `[INIT] GNSS: /dev/ttyAMA5（9600 bps）`
- [ ] 5 分ほどで `[AIRTIME] …%（… 秒 / 仮の上限 360 秒）…`

## 7. スマホで確かめる

実証用のアプリ（e2227f8）でこの Pi につなぎ、ノード接続 → 詳細で:

- [ ] 「重複の排除: on / 回復で送り直し: on」と出る
- [ ] 「電波の使用量を開く」で使用率が出る
- [ ] メッシュのノードの「更新」で、ほかの Pi が「生きている・◯分前に確認」と出る（出ていれば話せている）
- [ ] GNSS のある Pi は、位置の取り方の画面でノードの位置を受け取れる

ANNOUNCE は約 15 分ごとなので、起動直後はほかの Pi がまだ一覧に出ないことがある。数分待つか、ほかの Pi のスマホからメッセージを 1 通送ると早く出る。

## 通信できないとき（E220 のモードと SF）

2026-11-24 に pi2 と pi4 で通信できなかったときに調べた内容。**下の直し方のあと、pi2 と pi4 で通信できた**（2026-11-24、実機）。

### 見つかったこと

| | 内容 | 根拠 | 確かさ |
|---|---|---|---|
| ① pi4 | E220 が通常モードでない（WOR 受信モード）。普通の電波を送受信しない | 再起動の直後に `pinctrl get 5,6` が GPIO5 = `lo`、GPIO6 = `ip … hi`。`config.txt` に `gpio=5,6=op,dl` がない | 確定 |
| ② pi2・pi4 | SF は原因ではなかった。Pi 側も E220 本体も SF9・125 kHz（意図した設定） | setting.ini と `--list` の両方で確認。pi1 は 11/20 の時点で `sf=7` だったが、11/24 の doctor では setting.ini・E220 本体とも SF9 | 確定 |
| ③ 両方 | 古い `lpwa.sh` のまま `service install` した。起動前に E220 を通常モードにする処理が入っていない | pi4 は `e220_mode` が 0。pi2 は起動時のプロセス番号（6487→6489）に `pinctrl` 2 回分が入らない | pi4 は確定、pi2 は推定 |
| ④ pi4 | E220 が設定モードで 1 バイトも応答しなかった | `gpio=5,6=op,dl` を入れ、電源を完全に切って入れ直すと応答した。Pi 側のシリアルの設定は正しかった | 応答の回復は確定。どちらが効いたかは不明 |
| ⑤ pi4 | **E220 に ADREN の設定が書き込まれていない**（CH 15・透過モード・RSSI 無効・送信電力 Unavailable）。pi2 は CH 0・Fixed・RSSI 有効・13 dBm | `--list`（応答 `00 00 70 00 0f 03 00 00`）。チャンネルが違うと通じない | 確定。**これが通信できない直接の原因** |

知っておくこと:

- **`[LoRa Send]` は、Pi が E220 に渡した記録。電波が出た証拠ではない。** 相手に届いたかは、相手の `[LoRa Recv]` で見る
- **E220 本体の SF・帯域は電源を切っても残る。** アプリの距離テストで SF を変えると E220 に書き込まれる。setting.ini は変わらないので、サービスを再起動すると Pi 側の計算だけ setting.ini の値に戻り、E220 と食い違う
- **SF・帯域・チャンネルのどれかが違う Pi とは、まったく通じない**（エラーは出ない）
- `config.txt` に何もなくても、距離テストなどで Pi が通常モードに戻していれば `lo` に見える。再起動すると元に戻るので、`config.txt` も必ず見る

### A. 調べる（通じない Pi の両方で）

```bash
grep -c e220_mode ~/adren/lpwa/lpwa.sh; grep -E '^(sf|bw|own_channel)=' ~/adren/lpwa/config_code/setting.ini; grep -n 'gpio=5,6' /boot/firmware/config.txt; systemctl cat adphone-bridge | grep pinctrl; pinctrl get 5,6
```

| 見るところ | 正しい状態 | 違うとき |
|---|---|---|
| 1 行目の数字 | 8 | 古い版。C へ |
| `sf` / `bw` / `own_channel` | 9 / 125 / 0 | setting.ini を直してから B へ |
| `gpio=5,6=op,dl` | 出る | C へ |
| `ExecStartPre=-/usr/bin/pinctrl …` | 2 行 | C へ |
| GPIO5・GPIO6 | 2 本とも `lo` | C へ（`hi` があれば E220 は通常モードでない） |

距離テストで SF を変えた記録があるか:

```bash
sudo journalctl -u adphone-bridge --no-pager | grep '\[RANGE\] SF='
```

### B. E220 本体の設定をそろえる（通じない Pi の両方で）

```bash
~/adren/lpwa/lpwa.sh service stop
```

```bash
pinctrl set 5 op dh && pinctrl set 6 op dh
```

```bash
cd ~/adren/lpwa/config_code && sudo timeout 20 ../../ble_final_version/.venv/bin/python config_cui.py /dev/ttyS0 --list
```

**Command Response が空（`[]`）で `not enough values to unpack` と出たら、`--apply` をせずに E へ。**

`SF: 9, BW:125kHz`、`CH : 0`、`200bytes`、`13dBm`、`RSSI Byte : Enable`、`Fixed transmission mode` と違うところがあれば、setting.ini の値を書き込む（`--list` に出ない暗号キーもそろう）。

```bash
cd ~/adren/lpwa/config_code && sudo timeout 20 ../../ble_final_version/.venv/bin/python config_cui.py /dev/ttyS0 --apply
```

書き込めると、`--apply` の Command Response は次のようになる（SF9 のとき。`0xNN` は `own_address`、pi4 なら `0x04`）。空なら書き込めていない。

```
['0xc1', '0x00', '0x08', '0x00', '0xNN', '0x70', '0x01', '0x00', '0xc5', '0x00', '0x00']
```

もう一度 `--list` を打って確かめる。**途中で失敗しても、最後に必ず通常モードへ戻す。**

```bash
pinctrl set 5 op dl && pinctrl set 6 op dl
```

### C. 起動時から通常モードにする

新しい配布物を送り直して展開し（手順 1・2）、次を打つ。

```bash
grep -q '^gpio=5,6=op,dl' /boot/firmware/config.txt || echo 'gpio=5,6=op,dl' | sudo tee -a /boot/firmware/config.txt
```

```bash
cd ~/adren/lpwa && ./lpwa.sh service install
```

```bash
sudo reboot
```

入り直して、`pinctrl` の行が 2 つ、GPIO が 2 本とも `lo` なら OK。

```bash
systemctl cat adphone-bridge | grep pinctrl; pinctrl get 5,6
```

### D. 通じたか確かめる

2 台を数 m 離して置く。片方で `./lpwa.sh service log` を開いたまま、もう片方を `./lpwa.sh service restart` する。**1 分ほどで `[LoRa Recv]` が出れば、その向きは通っている。** 逆向きも確かめる。初めて聞いた相手なら `[MESH] ピア 0x…` も出る。

確認が済むまで、アプリの距離テストで SF を変えない。変えたときは、終わったら全台を SF9・125 kHz に戻す。

### E. E220 が応答しないとき

`--list` の Command Response が空のとき。サービスは止めたままで行う。

1. Pi 側を見る。GPIO14・15 が `TXD1`・`RXD1`、`/dev/serial0 -> ttyS0`、`enable_uart=1` があり、`inactive` なら正しい

   ```bash
   pinctrl get 14,15; ls -l /dev/serial0 /dev/ttyS0; grep -n enable_uart /boot/firmware/config.txt; systemctl is-active serial-getty@ttyS0
   ```

2. E220 の TXD が来ているか見る。1 行目が `hi` なら来ていそう、`lo` なら未接続か電源が来ていない

   ```bash
   pinctrl set 15 pd; sleep 0.3; pinctrl get 15; pinctrl set 15 pu; pinctrl get 15
   ```

3. `config.txt` に `gpio=5,6=op,dl` を入れて（C）、`sudo poweroff` → 電源ケーブルを抜いて 10 秒待つ → 入れ直す（`reboot` では E220 の電源は切れない）。サービスを止めて、B の `--list` をもう一度打つ
4. まだ空なら、電源を切って配線を見る（[new_pi_setup.md](new_pi_setup.md) の「配線」）。HAT なら挿し込みも見る
5. まだ空なら、動いている Pi の E220 と入れ替える。応答が出れば元の E220 の不良、出なければ Pi 側の問題

## 戻す

### おすすめ: 更新前の版のアーカイブを上書きする（控えを使わない）

PC の `C:\Users\PC2202\adphone\adren-pi.tar.gz` は、更新前の版（3eafe33）と中身がすべて一致する（125 ファイルを照合済み）。`state/`・setting.ini・`.venv` は入っていないので、鍵に触らずに戻せる。

```powershell
scp C:\Users\PC2202\adphone\adren-pi.tar.gz <ユーザー名>@<piNのIP>:~/
```

```bash
~/adren/lpwa/lpwa.sh service stop
tar -xzf ~/adren-pi.tar.gz -C ~
~/adren/lpwa/lpwa.sh service start
```

### 控えから戻す場合

まず、控えに鍵が入っていることを確かめる。**`identity.key` がなければ、戻す前に手順 2 の方法で足す。** 鍵がないまま戻すと新しい鍵が作られ、ほかの Pi から「登録済みと違う鍵」として拒まれる。

```bash
sudo ls -l ~/adren.bak-1120/lpwa/config_code/state
```

`identity.key` があれば:

```bash
~/adren/lpwa/lpwa.sh service stop
sudo mv ~/adren ~/adren.new && sudo mv ~/adren.bak-1120 ~/adren
~/adren/lpwa/lpwa.sh service start
```

`rm -rf` は使わない（今の版は `~/adren.new` に残る）。控えを取ったときの版に戻る。**1 台でも戻したら、残りの全台の `msg_dedup` を off にして `service restart`**（古い版の Pi のスマホで文字化けが出るため）。`dtoverlay=uart5` は戻さなくてよい。

## 進み具合の記録

| Pi | own_address | 更新 | setting.ini | GNSS | ログ | スマホ | メモ |
|---|---|---|---|---|---|---|---|
| pi1 | 1 | ✓ | ✓ | `/dev/ttyAMA5` | ✓ | | 11/24: NG 0 件（報告）。SF9。pi7 と双方向に電波が届いている |
| pi2 | 2 | ✓ | ✓ | `/dev/ttyAMA5` | ✓ | | 11/24: doctor NG 0 件。pi4 と通信できた |
| pi3 | 3 | | | | | | |
| pi4 | 4 | ✓ | ✓ | `/dev/ttyAMA5` | ✓ | | 11/24: E220 に書き込み、doctor NG 0 件。pi2 と通信できた |
| pi5 | 5 | | | | | | |
| pi6 | 6 | | | | | | |
| pi7 | 7 | ✓ | ✓ | なし | ✓ | | 11/24: NG 0 件（報告）。E220 未設定だったのを setup で修正。電源の入れ直し後は未確認 |
| pi8 | 8 | | | | | | |
| pi9 | 9 | | | | | | |
| pi10 | 10 | | | | | | |
