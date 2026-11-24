# 11/21 実証機の更新手順（pi3 以降）

- 対象: pi3 以降の Pi（pi1 は更新・setting.ini の確認済み、pi2 は同じ手順で更新中）
- 入れる版: `feature/drill-meter-presence`（f4bac0f）。配布物は PC の `C:\Users\PC2202\adphone\adren-pi-drill.tar.gz`
- 入る機能: 電波の使用量メーター、ノードの生存の表示、重複の排除（R2）、回復で送り直し（R1）、GNSS の 15 バイト化、E220 を通常モードにする修正（80e7839）
- アプリ: 同じブランチ（e2227f8）からビルドしたもの
- 実機では未確認のまま投入する版。おかしければ「戻す」で 11/20 の版に戻す

**この手順は、すでに ADREN が入っている Pi の更新用。** 先に `ls ~/adren/lpwa/config_code/setting.ini` を打ち、`No such file or directory` なら初回セットアップが要る（UART・E220 のモード・Bluetooth・`.venv`・setting.ini・サービスの登録）。手順は [setup_raspberry_pi.md](../setup_raspberry_pi.md)（配布物の作り方は飛ばし、`adren-pi-drill.tar.gz` を使う）。`/boot/firmware/config.txt` の `gpio=5,6=op,dl` は初回の Pi に必ず入れる。

以下、`N` は Pi の番号（pi3 なら 3）。`<ユーザー名>` と `<piNのIP>` は各 Pi のものに置き換える。

## 0. 先に決めておくこと

| 項目 | 決め方 |
|---|---|
| `own_address` | Pi ごとに重ならない番号（piN なら N） |
| `node_name` | `piN` |
| GNSS（L76K） | つないでいるか。つないでいなければ `[GNSS]` の `port=` は空 |
| R1・R2 | **全台で同じにする**。on にするのは全台をこの版にしてから |

全台で同じにする値（pi1 と同じ）:

| 項目 | 値 |
|---|---|
| `sf` / `bw` / `own_channel` | 7 / 125 / 0 |
| `group_key_hex` | pi1 と同じ（鍵そのものは書かない。手順 5 の 8 文字で比べる） |
| `group_key_id` | 0 |
| `msg_dedup` / `resend_on_recovery` | on / on |

`sf`・`bw`・`own_channel` が違うと、その Pi とは話せない。`group_key_hex` だけ違うと、個別あては届くが全体あて（チャット・災害投稿）が届かず、中継もしない。`msg_dedup` は古い版の Pi が混ざると文字化けが出る。

## 1. PC から送る

PowerShell で:

```powershell
scp C:\Users\PC2202\adphone\adren-pi-drill.tar.gz <ユーザー名>@<piNのIP>:~/
```

## 2. Pi で入れ替える

SSH でログインして:

```bash
./adren/lpwa/lpwa.sh service stop
ls -d ~/adren.bak-1120
sudo cp -a ~/adren ~/adren.bak-1120
sudo ls -l ~/adren.bak-1120/lpwa/config_code/state
tar -xzf ~/adren-pi-drill.tar.gz -C ~
```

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
- `pinctrl get 5,6` が 2 本とも `lo` であること。`hi` があると E220 は送受信しない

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
| pi1 | 1 | ✓ | ✓ | `/dev/ttyAMA5` | | | |
| pi2 | 2 | | | uart5 未設定 | | | |
| pi3 | 3 | | | | | | |
| pi4 | 4 | | | | | | |
| pi5 | 5 | | | | | | |
| pi6 | 6 | | | | | | |
| pi7 | 7 | | | | | | |
| pi8 | 8 | | | | | | |
| pi9 | 9 | | | | | | |
| pi10 | 10 | | | | | | |
