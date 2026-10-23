# 実験用ノードの使い方（卒業研究）

`tools/exp_node.py` は、実験の設定（JSON）に従って M0〜M4 のどれかで起動し、決まった送信スケジュールで
実験 ID 入りのメッセージを送り、ログ（`mesh/explog.py` の JSONL）を書いて終わる。BLE は使わない。
方式・変数・指標の定義は [docs/research/experiment_plan.md](../../docs/research/experiment_plan.md)。

> **実証・訓練で使う機材（11 月の 10 台など）では使わない。** 予備機だけで行う
> （`docs/hardware/productization/test_plan.md` のルール）。

## 1. 設定

全ノードで同じファイルを使う。各ノードは `setting.ini` の `own_address` に当たる部分だけを行う。

| 項目 | 必須 | 内容 |
|---|---|---|
| `run_id` | ○ | 試行 ID。ログは `<log-dir>/<run_id>/<addr>.jsonl` |
| `run_no` | ○ | 実験 ID に入る試行番号（0〜65535） |
| `method` | ○ | `M0`（直接）/ `M1`（固定中継）/ `M1+`（冗長度 2）/ `M2`（管理型フラッディング）/ `M3`（経路制御 + ACK、送信箱は送り直さない）/ `M4`（M3 + 送信箱の送り直し） |
| `flows` | ○ | `[[送信元, 宛先], ...]` |
| `relays` | M1・M1+ | 中継を許すノード（`ROUTER`）。ほかは `CLIENT_MUTE` |
| `peers` | | ANNOUNCE を待つ相手。省略すると `flows` と `relays` に出てくるノード |
| `messages` / `mean_interval` / `payload_len` | | 件数（既定 20）・送信間隔の平均（秒, 指数分布, 既定 30）・本文の長さ（既定 30。10 以上） |
| `schedule_seed` | | 送信スケジュールの乱数の種。**方式を変えても同じ種なら同じ送信時刻・宛先になる** |
| `warmup` / `drain` | | 起動から送信開始までの秒（既定 120）／最後の送信の後に待つ秒（既定 120。M4 で長い途絶を見るときは 1800 以上） |
| `start_at` | | 送信の基準時刻（時計の秒, UNIX 時刻）。時刻同期（P1-3）ができたら全ノードで同じ値を入れる。省略すると各ノードの起動時刻 + `warmup` |
| `hop_limit` | | 既定 3（M0 は 0） |
| `outbox` | | M4 の `retry_base`（既定 300 秒）・`retry_max`（既定 3600 秒）・`hold_sec`（既定 24 時間） |
| `topology` | | 論理的なリンク遮断（§1.1）。省略すると遮断しない |
| `condition` | | 条件の名前（例 `"E1-T2-M2-stop"`）。分析（`python3 -m analysis.report`）で試行をまとめるのに使う。同じ条件を繰り返すときは `run_id` だけ変える |

例: [examples/T1-M2.json](examples/T1-M2.json)、[examples/T2-M4.json](examples/T2-M4.json)（屋外で距離を取る場合）、
[examples/T1-M2-desk.json](examples/T1-M2-desk.json)、[examples/T2-M4-desk-outage.json](examples/T2-M4-desk-outage.json)（机上で遮断表を使う場合）

### 1.1 論理的なリンク遮断（`topology`）

机上に並べると全員が互いに届くので、受信側で「トポロジにないリンク」「途絶中のリンク」から来たパケットを捨てて
形と途絶を作る（`mesh/linkfilter.py`）。送り手は電波を出すので、送信時間と衝突は本物のまま。

```json
"topology": {
  "links": [[1, 2], [2, 3]],
  "outages": [
    {"type": "link_outage", "links": [[2, 3]], "start": 0, "duration": 600},
    {"type": "random_link_outage", "links": "all", "mean_up": 300, "mean_down": 120}
  ],
  "seed": 1
}
```

- `links`: 届いてよいリンク。省略すると全員が届く（途絶だけを入れたいとき）
- `outages`: シミュレータの `sim/faults.py` と同じ書き方。時刻は**送信開始からの秒**。`"isolate:N"`（N を切り離す）・`"all"`（トポロジのすべてのリンク）が使える。`node_stop` は書けない（ノードの停止は実験用ノードを止めて起動し直す）
- `seed`: ランダムな断続の乱数の種（省略すると `schedule_seed`）。**同じ種・同じトポロジならシミュレーションと同じ時刻に切れる**
- 直前の送り手はパケットのヘッダ（`last_hop`）で判定する。旧方式（v1）のパケットは読めないので捨てずに通す
- 捨てたパケットはログの `rx` に `dropped: true` と理由（`cut`: masked / outage）で残る。`exp_summary.py` は捨てた数と、遮断したはずのリンクから通ったパケット（あれば警告）を出す

**限界**: 机上では全員が強い電波で届くので、つながっているリンクの品質は屋外より良く、捨てたパケットも強い干渉になる
（衝突の起き方が屋外と違う）。時刻同期（P1-3）の前は各ノードの送信開始の時刻が起動のずれだけずれるので、
途絶の始まりと終わりの数秒は片方向だけが切れていることがある。

## 2. 手順（予備機 2〜4 台）

1. 全台で同じコミットにそろえる（`git rev-parse --short HEAD` を記録）。`setting.ini` の `own_address` は台ごとに別、無線の設定（sf・bw・transmitting_power）は全台で同じにする
2. ブリッジを止める（同じシリアルを使うため。動いていると `exp_node.py` は起動を拒否する）

   ```bash
   sudo systemctl stop adphone-bridge
   ```

3. 確認（無線を開かない）

   ```bash
   cd ~/adren/lpwa      # 配置先に合わせる
   python3 tools/exp_node.py --config experiments/examples/T1-M2.json --dry-run
   ```

4. 全台で、できるだけ同時に起動する（`start_at` を使わないときは、起動のずれがそのまま各ノードの送信開始のずれになる。送信元が 1 台の流れ（T1〜T3）なら到達率には影響しない）

   ```bash
   sudo python3 tools/exp_node.py --config experiments/examples/T1-M2.json --log-dir ~/explog
   ```

   最後の送信 + `drain` で自動で終わる。`Ctrl+C` / `SIGTERM` で止めた場合も `run_end` を書いて終わる
5. 全台の `~/explog/<run_id>/` を 1 か所に集めて確かめる（1 試行分をその場で見る）

   ```bash
   python3 tools/exp_summary.py ~/collected/T1-M2-r01
   ```

   複数の試行・条件をまとめて比べる（信頼区間・図）ときは、PC で `analysis` を使う。設定に `"condition"`
   （例 `"E1-T2-M2-stop"`）を書いておくと、その名前で試行がまとまる

   ```bash
   python3 -m analysis.report ~/collected/ --out ~/results/E1 --compare E1-T2-M1-stop:E1-T2-M2-stop --figures
   ```

6. 実験が終わったらブリッジを戻す: `sudo systemctl start adphone-bridge`

## 3. ログで確かめること

- 各ノードの `ready`: `complete: false` なら、送信開始の時点で ANNOUNCE が届いていない相手がいる。方式を変えた直後は、隣の役割（ROUTER / CLIENT_MUTE）が前の試行のまま残っている可能性がある
- `exp_summary.py` の警告: `seq` の欠番（ログの取りこぼし）、壊れた行（電源断）
- ノードを止めて起動し直す試行では、同じ `run_id` で起動し直す。過ぎた時刻のメッセージは送らず `skipped` に記録され、M3・M4 の送信箱（`<run_id>/store-<addr>.db`）は残っていた分を送り直す

## 4. 予備機での確認（P0-4・P1-1 の完了条件）

- [ ] M0・M1・M1+・M2・M3・M4 をそれぞれ 20 件送り、`exp_summary.py` で到達率が出る
- [ ] 1 時間動かして、ログに欠番がない（`exp_summary.py` の警告なし）。ログを有効にしたときの処理の遅れが問題にならない
- [ ] `setting.ini` の `group_key_hex` がログに出ていない
- [ ] 机上の 3 台で `examples/T1-M2-desk.json` を動かし、M2 では 1→3 が届き、同じ設定を `"method": "M0"` にすると届かない（T1 が遮断表で成り立つ）。`exp_summary.py` に「捨てられずに通った」の警告が出ない
