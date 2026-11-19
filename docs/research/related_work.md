# 先行研究の調査（卒業研究: LoRa マルチホップ網の中継冗長性と蓄積転送）

- 作成: 2026-10-23（Phase 2 の成果物）
- 方法: Crossref / OpenAlex の書誌レコード、Web 検索、手元の PDF（`論文/CANDAR/paper/先行研究調査-引継ぎ/`）の本文
- 関連: [research_plan.md](research_plan.md) §5（新規性の判定）

> **確認レベルの表記**
> - **本文**: 本文（手法・実験条件・結果）を読んだ
> - **要旨**: 書誌レコードの要旨だけを読んだ。手法・条件の細部は分からない
> - **書誌**: タイトル・著者・掲載先・DOI の実在だけを確かめた
> - **未確認**: 実在または内容を確かめられなかった
>
> 表の「文献が示す事実」は文献に書いてあること、「本研究との関係」は筆者（研究計画作成者）の解釈。要旨しか読んでいない文献について、本文の内容を推測で書かない。

---

## 1. 指定された候補文献の検証

### 1.1 プロンプトで指定された 4 件

| 候補 | 検証結果 | 正しい書誌情報 | 確認レベル |
|---|---|---|---|
| LoRa マルチホップ・メッシュのサーベイ（DOI 10.1145/3638241） | **実在・一致** | A. W.-L. Wong, S. L. Goh, M. K. Hasan, S. Fattah, "Multi-Hop and Mesh for LoRa Networks: Recent Advancements, Issues, and Recommended Applications," *ACM Computing Surveys*, vol. 56, no. 6, pp. 1–43, 2024. | 要旨 |
| R-AODV / LoRa メッシュ（IEEE Xplore 10317648） | **実在・一致** | J. Thaenthong, T. Pimsen, K. Chidchuea, "R-AODV: Reverse Ad-Hoc On-Demand Distance Vector Routing Algorithm With LoRa Mesh Based for Emergency Alert System," *ICITEE 2023*, pp. 143–148. DOI 10.1109/ICITEE59582.2023.10317648 | 要旨（非オープンアクセス。IEEE Xplore は取得不可） |
| 災害後の通信アーキテクチャのレビュー（DOI 10.1109/OJCOMS.2022.3192040） | **実在・一致** | M. Matracia, N. Saeed, M. A. Kishk, M.-S. Alouini, "Post-Disaster Communications: Enabling Technologies, Architectures, and Open Challenges," *IEEE Open Journal of the Communications Society*, vol. 3, pp. 1177–1205, 2022. | 要旨（オープンアクセス。本文は未読） |
| BLE と LoRa/LoRaWAN の災害通信システム（DOI 10.1109/ACCESS.2025.3575712） | **実在・一致** | O. Pinarer, O. Komili, "Humanity Lifeline: A Resilient Communication and Sensor Network Framework for Disaster Response," *IEEE Access*, vol. 13, pp. 95922–95933, 2025. | 要旨（本文は未読） |

### 1.2 旧メモ（2026-05 作成）の誤り

`論文/CANDAR/paper/先行研究調査-引継ぎ/AdPhone_Related_Work_Research_v2.md` を引用する場合は次を直すこと。

| 旧メモの記載 | 確認した事実 |
|---|---|
| ACM Computing Surveys のサーベイ「Sun et al., 2024」 | 著者は **Wong, Goh, Hasan, Fattah**（Crossref） |
| Rapid and Resilient LoRa Leap「Sahota et al., 2024」 | 著者は **Ranasinghe, Udara, Mathotaarachchi ほか**、*Sensors* 24(18), 5960, 2024, DOI 10.3390/s24185960（手元 PDF 本文の表紙） |
| LOCATE「Iannacci et al., 2020」 | **Sciullo, Fossemo, Trotta, Di Felice**, GLOBECOM 2018（DOI 10.1109/GLOCOM.2018.8647177）と、雑誌版 **Sciullo, Trotta, Di Felice**, *Ad Hoc Networks* vol. 96, 101993, 2019（DOI 10.1016/j.adhoc.2019.101993）（OpenAlex） |
| `LOCATE.pdf` | **中身は別の論文**（"vONTSS: vMF based semi-supervised neural topic modeling…"）。LOCATE の本文は手元にない |
| 「LOCATE は 99% の配信成功率」 | 要旨・本文で確認できていない。**引用しない** |

---

## 2. 先行研究比較表

### 2.1 本研究の問い（中継冗長性・蓄積転送・障害条件）に直接関わるもの

| # | 文献 | 対象とする問題 | ネットワーク構成 | 通信方式・中継 | 実験環境・ノード数 | 障害・負荷の条件 | 評価指標 | 主な結果（文献が示す事実） | 限界・未検証の条件 | ADREN との共通点 | ADREN が追加で検証できる可能性（解釈） | 確認 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Thaenthong ほか, R-AODV, ICITEE 2023 | 緊急警報。1 対 1 LoRa の距離不足と予備経路のなさ | ゲートウェイ + メッシュノード | R-AODV（逆方向 AODV） | 実機（台数は要旨に記載なし） | 1 対 1、多段、**ノード故障** | 遅延、利用者満足度 | 隣ノードへ平均 0.82s、通常時 1.54s、**ノード故障時 11.65s** | 要旨に到達率・台数・距離がない | 中継ノード故障時の経路切り替え | 到達率と通信負荷を同時に測る。経路制御型と冗長中継型の比較 | 要旨 |
| 2 | Schmidt, Kuntke, Bauer, Baumgärtner, BPoL, IEEE GHTC 2023, DOI 10.1109/GHTC56179.2023.10354717 | 災害時の低コスト通信 | LoRa D2D + DTN | 遅延耐性ネットワーク（DTN）を LoRa に適用 | 要旨に記載なし | 「厳しい条件」に対応すると記載 | 要旨に記載なし | 要旨では「類似のメッシュ型アプリより優れる」と主張 | **本文未入手**。DTN 方式・比較条件・指標が不明 | 蓄積転送、災害用途 | **要確認（最重要）**: 本文がメッシュ型 vs DTN を同条件で比べているなら、H2 の新規性は大きく下がる | 要旨 |
| 3 | Kietzmann ほか, "Delay-tolerant ICN and its application to LoRa," ACM ICN 2022, DOI 10.1145/3517212.3558081 | 往復遅延の非常に長い LoRa エッジ網での情報取得 | LoRa（ICN） | 遅延耐性 ICN（定期ポーリング、RICE 型、reflexive forwarding） | 市販 IoT 機器（台数は未確認） | 長く不規則な遅延 | 効率・電池寿命 | 定期ポーリングは長く不規則な遅延で不利、reflexive forwarding が散発的なデータに適する（検索結果の要約） | 要旨レベルの確認。マルチホップ中継・ノード故障は扱っていない模様（未確認） | 遅延耐性を LoRa に持ち込む | 中継冗長性と組み合わせた評価 | 書誌＋要旨（検索要約） |
| 4 | Khamaisi, Kamer, Rodrigues, "Bridging Technical Capability and User Accessibility: Off-grid Civilian Emergency Communication," ACM IoT 2025, DOI 10.1145/3770501.3770505（arXiv 2509.22568） | 市民の緊急通信の技術性能と使いやすさ | Meshtastic ベースの LoRa メッシュ + スマホ（BLE） | Meshtastic の管理型フラッディング | 実機 **10 台**、チューリッヒ市街、868/433MHz、ShortFast/LongFast | 距離を伸ばす range test。中央の送信ノード 1 台 → 移動する受信ノード | PDR、RSSI、SNR、距離、SUS | 868MHz LongFast で **1.2km・PDR 92%**、SUS 74/100 | 中継ノード故障・リンク断続・蓄積転送・負荷は評価していない（本文の評価は range と使いやすさ） | スマホ + BLE + LoRa メッシュ + 公開鍵 | 障害条件下の配送（故障・断続）と蓄積転送 | **本文** |
| 5 | Pueyo Centelles ほか, "LoRaMoto," *Future Generation Computer Systems* 115 (2021) 150–170, DOI 10.1016/j.future.2020.07.040 | 地震後の市民の安否把握 | 家庭の LoRa 端末 + LoRaWAN ゲートウェイ。端末間の再送で到達範囲を補う | LoRaWAN（上り）+ 端末による転送 | **シミュレーション**（チリ・コキンボを想定） | ゲートウェイ不足・電波の悪い端末 | 配送率・容量 | 端末間の転送で到達できる端末が増える（本文） | LoRaWAN 前提。実機の多段評価ではない | 災害・市民・LoRa | LoRa P2P の多段、実機 | 本文（一部） |
| 6 | Sciullo ほか, LOCATE, GLOBECOM 2018 / *Ad Hoc Networks* 96 (2019) | 基盤のない環境でのスマホ緊急通信 | スマホアプリ + LoRa D2D 多段 | 独自の配信プロトコル。**フラッディング方式と比較** | 実験（短文・長距離）+ 大規模シミュレーション | — | 要旨に記載なし | 要旨では、フラッディング方式と比べたと記載 | 本文未入手（手元の PDF は別論文） | スマホ + LoRa 多段 | 障害条件下の比較 | 要旨 |
| 7 | Ranasinghe ほか, "Rapid and Resilient LoRa Leap," *Sensors* 24 (2024) 5960 | 地震早期警報の分散配信 | 家庭のセンサ + 中継ノード | 短いホップ・低い SF のマルチホップ放送 | **シミュレーション**（FLoRa を拡張）+ NZ の事例比較 | — | 配信時間 | SF8 で 30km の都市域の全センサへ 2.4 秒以内（本文要旨） | 放送専用。ユニキャスト・ACK・蓄積転送なし | 多段の放送、災害 | 双方向・配送確認・障害時 | 本文（要旨・序論） |
| 8 | Marrara ほか, "Multi-Hop LoRa Communication for Natural Disaster Management: A Field Test," ICT-DM 2023, DOI 10.1109/ICT-DM58371.2023.10286960 | 水害管理のデータ収集 | D2D 多段 LoRa | — | フィールド試験（イタリア・カラブリア） | — | — | 未確認 | 本文未入手 | 実機の多段フィールド試験 | 試験方法の参考 | 書誌 |
| 9 | Wong ほか, ACM CSUR 56(6), 2024 | LoRa 多段・メッシュの研究動向 | — | 4 分野（エネルギー、同時アクセスとデューティ比、ルーティング、セキュリティ）で整理 | 2015–2023 の文献 | — | — | 反応型ルーティングが拡張性と電力でやや有利、同時アクセスの結論は割れる（要旨） | サーベイ | — | 本研究の位置づけ（ルーティング分類・評価指標の標準） | 要旨 |
| 10 | Matracia ほか, IEEE OJ-COMS 3, 2022 | 災害後通信の技術・アーキテクチャ | 地上・空中・宇宙の統合 | ネットワーク層で DTN・ルーティング・SDN を整理 | サーベイ + シミュレーション | — | — | 災害後ネットワークの研究課題の整理（要旨） | LoRa 特化ではない | 背景（災害時の通信の分類） | 序論・背景の根拠 | 要旨 |
| 11 | Pinarer, Komili, "Humanity Lifeline," *IEEE Access* 13, 2025 | 災害対応の通信・センサ網 | BLE + LoRa/LoRaWAN のハイブリッド、独自ハード（RA4W1）、P2P とクラウド両対応のゲートウェイ | — | 高トラフィック・**ネットワーク途絶**・環境条件を変えた試験 | 途絶あり | 配送成功率 | **配送成功率 99%**（要旨） | 本文未読。途絶の作り方・中継方式・試行数が不明 | BLE + LoRa + 途絶時の配送 | 本文を読み、途絶条件と比較対象を確認してから差分を判断する | 要旨 |

### 2.2 方式・実装の参考（ルーティング・メッシュ一般）

| # | 文献・資料 | 内容（事実） | 本研究との関係（解釈） | 確認 |
|---|---|---|---|---|
| 12 | Lundell ほか, "A Routing Protocol for LoRa Mesh Networks," IEEE WoWMoM 2018, DOI 10.1109/WOWMOM.2018.8449743 | LoRa メッシュ用ルーティングの初期の提案 | 経路制御型の系譜 | 書誌 |
| 13 | Pueyo Centelles ほか, "A Minimalistic Distance-Vector Routing Protocol for LoRa Mesh Networks," *IEEE Access*, 2024, DOI 10.1109/ACCESS.2024.3443605 | 送信時間（ToA）を指標にした距離ベクトル（旧メモでは FLoRa + OMNeT++ で評価） | 送信時間を経路の指標にする考え方は ADREN のリンク品質コストと近い | 書誌（評価環境は旧メモの記載で未確認） |
| 14 | Solé ほか, LoRaMesher（UPC, 2022 会議論文 / *SoftwareX* 2026） | ESP32 + SX1276 上の先行型距離ベクトル。実機で複数トポロジを評価 | 実機メッシュ評価の方法の参考 | 書誌（会議名は未確認） |
| 15 | Meshtastic "Mesh Broadcast Algorithm"（https://meshtastic.org/docs/overview/mesh-algo/）・Store & Forward モジュール | 管理型フラッディング（待ち時間・再送の取りやめ）、2.6 以降の DM は next-hop。S&F はルーター役のノードが履歴を保持 | `managed_v2` の手本。**査読論文ではない**。PDR を系統的に評価した論文は今回の検索では見つからなかった | 公式文書 |
| 16 | MeshCore（https://github.com/meshcore-dev/MeshCore） | 初回フラッディング → 経路学習 → DIRECT | `routed_v2` の手本。査読論文ではない | 公式リポジトリ |
| 17 | Aramaki ほか（漢字表記は未確認）, "920MHz帯Private LoRaにおけるTCP再送抑制のためのACK複製手法," 情報処理学会研究報告 2026-IOT-72(24) | 停止待ち型の TCP では ACK の損失がデータの損失並みに効く。ACK を 2 系統で複製して改善（単ホップ・多段の実機） | 国内・920MHz・実機・多段で、ACK 損失が性能を左右するという知見。ADREN の「ACK 損失 → 送り直し → 重複」と関係 | 要旨 |
| 18 | "Demo: Using LoRa Communications and Epidemic Routing in Disaster Rescue Operations," ECEASST | LoPy4 でオポチュニスティック（エピデミック）配送のデモ | DTN 型の LoRa 実装例 | 検索結果の要約のみ |

### 2.3 標準・規則

| 資料 | 内容 | 確認 |
|---|---|---|
| ARIB STD-T108（920MHz 帯テレメータ用・テレコントロール用・データ伝送用無線設備） | 920MHz 帯の送信時間・休止時間・キャリアセンス等の条件。ADREN の送信予算（`airtime_budget_sec`）の根拠になる | **未確認**（本文未読）。既存資料（`論文/NCSS2026/abstract.md` が IIS-26-074 経由で引く「令和4年総務省令第60号・1 時間 360 秒」）も一次資料で確かめていない |
| LoRaWAN Relay（TS011） | LoRaWAN の中継仕様。旧メモは「1 ホップ拡張のみ」と記載 | **未確認**（旧メモの記載。一次資料で確認すること） |

---

## 3. 研究ギャップの候補

### 3.1 既に行われていること（新規性として主張しない）

- LoRa のマルチホップ・メッシュを災害通信に使うこと（#1, #4–#8）
- 管理型フラッディング（#15、Meshtastic）、初回フラッディング → 経路学習（#16、MeshCore）
- 中継ノード故障時の経路切り替えの実装と遅延の評価（#1）
- LoRa に遅延耐性（DTN/ICN）を持ち込むこと（#2, #3, #18）
- スマホ + BLE + LoRa + 公開鍵の組み合わせ（#4, #11）
- 途絶を含む条件での高い配送成功率の報告（#11 の要旨: 99%）

### 3.2 今回の調査で見当たらなかった組み合わせ（暫定。追加調査で崩れる可能性あり）

| ギャップ候補 | 根拠 | 崩れる可能性 |
|---|---|---|
| G1. **中継の冗長性**（固定中継／管理型フラッディング／経路制御 + 区間再送）と**蓄積転送の有無**を、**同じ実装・同じ無線モデル**の上で要因を分けて比べ、**リンクの途絶時間**と**中継ノードの停止**を系統的に変えた評価 | #1 はノード故障の遅延のみ、#4 は range、#5・#7 はシミュレーションで障害を系統的に変えていない。#2・#11 は本文未読 | **#2（BPoL）と #11 の本文次第**。両方の本文を読むまで「暫定」 |
| G2. **1 時間あたりの送信時間の上限**（日本の 920MHz 帯の規則）を制約に入れたうえで、冗長性と再送の「効果とコスト」を到達率・電波占有時間の両方で示すこと | 海外の文献は 868MHz のデューティ比（1% 等）が前提。#9 はデューティ比を研究分野として整理 | 国内の研究会・紀要を J-STAGE / CiNii で調べていない（未調査） |
| G3. 送信完了・受信確認を返さない **UART 型の認証済みモジュール（E220）** で、立ち聞きによる区間確認を使ったときの再送コスト | ADREN 固有の実装条件 | 研究としての一般性は低い。主張の中心にはしない |
| G4. **実機測定で校正したシミュレータ**で、実機では作れない規模・障害を評価し、校正の手順と誤差を示すこと | #7 は FLoRa の拡張、#5 はシミュレーションのみ。校正の手順を明示した LoRa メッシュ研究は今回は見ていない | 一般的な手法であり、それ自体は新規性ではない。**研究の信頼性を支える方法**として位置づける |

### 3.3 本研究との差分（主張の仕方）

- 主張するのは「新しいルーティング方式」ではなく、**どの障害条件・負荷条件で、どの中継方式・蓄積転送の組み合わせが、どれだけの通信負荷と引き換えに到達率・遅延を改善するか（または改善しないか）という条件つきの定量的な知見**。
- 差分の中心は G1（要因分解した比較）と G2（送信時間制約下のコスト）。G4 は方法上の裏づけ。
- 「防災に使う」「LoRa を使う」「メッシュを作る」「蓄積転送を入れる」は、それだけでは差分にならない（§3.1）。

### 3.4 追加で必要な調査（P0）

1. **BPoL（#2）の本文**を入手する（大学図書館・文献複写、または著者に依頼）。DTN 方式・比較対象（どのメッシュ型アプリか）・途絶の作り方・指標を確認し、G1 を見直す
2. **Humanity Lifeline（#11）の本文**（IEEE Access はオープンアクセスの可能性が高い）。途絶の作り方と 99% の条件を確認
3. **LOCATE の雑誌版**（ボローニャ大学のリポジトリ hdl.handle.net/11585/801010 に公開版がある、と OpenAlex に記載）
4. **R-AODV（#1）の本文**: ノード数・故障の作り方・到達率
5. 国内文献: J-STAGE・CiNii・電子情報通信学会・情報処理学会で「LoRa」「マルチホップ」「蓄積転送」「DTN」「920MHz」「災害」
6. ARIB STD-T108 本文（送信時間の制限値と E220 の設定の対応）

---

## 4. 参考文献リスト

確認レベルを末尾に付す。卒業論文で引用する前に、本文を読んでいないもの（要旨・書誌）は本文で確かめること。

1. A. W.-L. Wong, S. L. Goh, M. K. Hasan, S. Fattah, "Multi-Hop and Mesh for LoRa Networks: Recent Advancements, Issues, and Recommended Applications," *ACM Comput. Surv.*, 56(6):1–43, 2024. https://doi.org/10.1145/3638241 〔要旨〕
2. J. Thaenthong, T. Pimsen, K. Chidchuea, "R-AODV: Reverse Ad-Hoc On-Demand Distance Vector Routing Algorithm With LoRa Mesh Based for Emergency Alert System," in *Proc. ICITEE 2023*, pp. 143–148. https://doi.org/10.1109/ICITEE59582.2023.10317648 〔要旨〕
3. M. Matracia, N. Saeed, M. A. Kishk, M.-S. Alouini, "Post-Disaster Communications: Enabling Technologies, Architectures, and Open Challenges," *IEEE Open J. Commun. Soc.*, 3:1177–1205, 2022. https://doi.org/10.1109/OJCOMS.2022.3192040 〔要旨〕
4. O. Pinarer, O. Komili, "Humanity Lifeline: A Resilient Communication and Sensor Network Framework for Disaster Response," *IEEE Access*, 13:95922–95933, 2025. https://doi.org/10.1109/ACCESS.2025.3575712 〔要旨〕
5. D. Schmidt, F. Kuntke, M. Bauer, L. Baumgärtner, "BPoL: A Disruption-Tolerant LoRa Network for Disaster Communication," in *Proc. IEEE GHTC 2023*, pp. 440–447. https://doi.org/10.1109/GHTC56179.2023.10354717 〔要旨〕
6. P. Kietzmann, J. Álamos, D. Kutscher, T. C. Schmidt, M. Wählisch, "Delay-Tolerant ICN and Its Application to LoRa," in *Proc. ACM ICN 2022*. https://doi.org/10.1145/3517212.3558081 〔書誌〕
7. K. Khamaisi, O. Kamer, B. Rodrigues, "Bridging Technical Capability and User Accessibility: Off-grid Civilian Emergency Communication," in *Proc. ACM IoT 2025*. https://doi.org/10.1145/3770501.3770505 （arXiv:2509.22568） 〔本文〕
8. R. Pueyo Centelles, R. Meseguer, F. Freitag, L. Navarro, S. F. Ochoa, R. M. Santos, "LoRaMoto: A communication system to provide safety awareness among civilians after an earthquake," *Future Gener. Comput. Syst.*, 115:150–170, 2021. https://doi.org/10.1016/j.future.2020.07.040 〔本文（一部）〕
9. L. Sciullo, F. Fossemo, A. Trotta, M. Di Felice, "LOCATE: A LoRa-based Mobile Emergency Management System," in *Proc. IEEE GLOBECOM 2018*. https://doi.org/10.1109/GLOCOM.2018.8647177 〔要旨〕
10. L. Sciullo, A. Trotta, M. Di Felice, "Design and performance evaluation of a LoRa-based mobile emergency management system (LOCATE)," *Ad Hoc Networks*, 96:101993, 2019. https://doi.org/10.1016/j.adhoc.2019.101993 〔書誌〕
11. V. Ranasinghe ほか, "Rapid and Resilient LoRa Leap: A Novel Multi-Hop Architecture for Decentralised Earthquake Early Warning Systems," *Sensors*, 24(18):5960, 2024. https://doi.org/10.3390/s24185960 〔本文（一部）〕
12. G. Marrara, C. Suraci, A. Tropeano, G. Bombino, G. Araniti, "Multi-Hop LoRa Communication for Natural Disaster Management: A Field Test," in *Proc. ICT-DM 2023*. https://doi.org/10.1109/ICT-DM58371.2023.10286960 〔書誌〕
13. D. Lundell, A. Hedberg, C. Nyberg, E. Fitzgerald, "A Routing Protocol for LoRa Mesh Networks," in *Proc. IEEE WoWMoM 2018*. https://doi.org/10.1109/WOWMOM.2018.8449743 〔書誌〕
14. R. Pueyo Centelles, R. Meseguer, F. Freitag, R. Baig Viñas, L. Navarro, "A Minimalistic Distance-Vector Routing Protocol for LoRa Mesh Networks," *IEEE Access*, 2024. https://doi.org/10.1109/ACCESS.2024.3443605 〔書誌〕
15. E. Aramaki, D. Nobayashi, K. Tsukamoto, T. Ikenaga, G. Sato, K. Takizawa（著者名の漢字表記は未確認）, "920MHz帯Private LoRaにおけるTCP再送抑制のためのACK複製手法," 情報処理学会研究報告 インターネットと運用技術（IOT）, 2026-IOT-72(24):1–7, 2026. 〔要旨〕
16. Meshtastic, "Mesh Broadcast Algorithm." https://meshtastic.org/docs/overview/mesh-algo/ 〔公式文書, 2026-10-23 閲覧〕
17. MeshCore. https://github.com/meshcore-dev/MeshCore 〔公式リポジトリ〕
18. ARIB STD-T108「920MHz帯テレメータ用、テレコントロール用及びデータ伝送用無線設備」〔**未確認**〕

---

## 5. 本文の確認（2026-11-12 追記）

中間発表の外部レビューで「要旨だけの文献では新規性の根拠が足りない」と指摘されたため、本文を探して読んだ。§2 の表の「確認」の列は、この節の結果で読み替える。

| # | 文献 | 本文を読めたか | 本文で分かったこと | 本研究との関係 |
|---|---|---|---|---|
| 11 | Pinarer, Komili, Humanity Lifeline（IEEE Access 2025、オープンアクセス） | **本文**（IEEE Xplore の HTML。表 3〜5 は画像で数値は未確認） | 実機。イスタンブールの 5 km 四方、LoRa-Router-Gateway 5 台・LifeLink 100 台・スマホ 500 台（実機 25 + エミュレーション 475）。「途切れ」は LoRaWAN（クラウドへの回線）を切ってゲートウェイ間の P2P 中継に切り替える試験で、成功 94%・回復 5 秒・損失 0.2%。高トラフィックで受信 99%・配送 98.8%・遅延 1.5 秒。機器の故障を起こす試験もあるが結果は表（画像）。**蓄積転送・送り直しの仕組みの記述なし。送信時間の制限・電波のコストの記述なし。方式の比較は他論文の数値との表だけ** | 重ならない。§3.2 G1 を崩さない |
| 7 | Ranasinghe ほか, LoRa Leap（Sensors 2024、オープンアクセス） | **本文**（MDPI の HTML。4〜7 章を通読、8 章の事例は省略） | FLoRa（OMNeT++）を拡張したシミュレーション + Lilygo LoRa32 8 台の小さな実機試験（届いた割合 90% / 82% / 48%）。一斉送信の管理型フラッディング（TTL・重複キャッシュ）。**失われたメッセージは回復しない（ACK・再送・蓄積転送なし）**。1 回の試行で 1 通だけ（混雑なし）。中継機の停止・途切れは変えていない。欧州の 1% のデューティ比は守るが、コストとして評価していない。比べたのは SF と中継機の間隔で、方式ではない | 重ならない |
| 5 | Pueyo Centelles ほか, LoRaMoto（FGCS 2021） | **本文**（著者グループのサイトの PDF。4.2 節・5〜7 章を通読） | FLoRa（OMNeT++）を改造したシミュレーション。チリ・コキンボの 1.4 × 2.5 km、家庭の端末 7,500 台、ゲートウェイ 75 台（故障を想定して 10 台も）、各 10 seed。LoRaWAN の上りに、**端末が周りの端末のパケットを受けてためておき、自分の送信の後に 1 段だけ転送する**仕組みを足す。**同じシミュレータで、受信確認なし／あり（再送を続ける）／あり（受け取ったら再送をやめる）と、転送の有無を比べた**。端末数（100〜18,000）・再送回数（0〜19）・送信間隔・ゲートウェイ数（1〜1,000）を変えた。指標は「少なくとも 1 回届いた端末の割合」。送信時間（time on air）は定性的に議論するが測っていない。デューティ比などの規則は扱っていない。時間で変わるリンクの途切れは扱っていない | **方法がいちばん近い**（同じ実装で受信確認・転送の有無を比べ、混雑と基盤の故障を変える）。違い: LoRaWAN のゲートウェイ向けの上りで、端末どうしの多段のメッシュではない／途切れの長さ・送信箱の送り直しを扱っていない／電波の使用時間をコストとして測っていない／日本の送信時間の上限を扱っていない。G1 は「LoRaWAN でない多段のメッシュで、途切れの長さと送信時間の上限を含めて」と狭めて書く |
| 2 | Schmidt ほか, BPoL（IEEE GHTC 2023） | **本文**（著者グループの公開版 PDF を別のネットワークで入手。全 8 ページを通読） | LoRa の D2D に DTN（Bundle Protocol, RFC 9171、dtn7-rs）を載せたオーバーレイ。**中継ノードもバンドルを預かって運ぶ（store-carry-forward）**。経路の決め方は 3 通り（Random、Quadrant（LoRAgent）、ブロードキャスト版 Spray and Wait）を**同じ実装で比較**。評価は実装をそのまま動かすエミュレータ LoRaEMU: ① 直線 5 台で送信をそろえて衝突を多くした条件（10 分、Quadrant で届いた割合 30〜50%）、② 3 km 四方 20 台（15 台が歩く速さで移動、5 通りの移動パターン）、③ Meshtastic のシミュレータ（Meshtasticator）の 20 台・10 通りの条件を移して比較（200 秒では Quadrant 40〜60%、追加時間 200 秒ありで中央値 80% と Meshtastic を上回る）、④ ダルムシュタット市の 17 台・1 時間。**途切れは移動で自然に起きるもので、長さは変えていない。中継ノードの停止は扱っていない。ACK は電波を使うので使わない**。デューティ比の制限に対応する設計（経路の決め方が送信時間の統計を使える）だが、**評価で送信時間・電波の使用量は測っていない**。信頼区間なし | 近い（DTN・同じ実装での方式比較）。違い: 移動を前提にした中継ノードのカストディ転送で、本研究（静止した拠点、送信元だけが持つ送信箱）と方式が違う／途切れの長さ・中継ノードの停止を系統的に変えていない／受信確認と冗長な中継の比較がない／電波の使用時間をコストとして測っていない／日本の送信時間の上限を扱っていない。§3.2 G1 は狭めた書き方（上の「新規性の書き方」）で成り立つ |
| 1 | Thaenthong ほか, R-AODV（ICITEE 2023） | **未読**。IEEE Xplore はログインが必要 | 要旨のみ（§2） | 要旨では遅延だけの評価で、重なりは小さいと見込む |

### 新規性の書き方（更新）

- 「同じ実装で方式を比べる」こと自体は [5] LoRaMoto も行っている。主張は「**LoRaWAN でない多段のメッシュで**、中継機の停止・**時間で変わる途切れの長さ**・混雑を系統的に変え、**届く割合と電波の使用時間（日本の送信時間の上限）を並べて**、中継の冗長性と蓄積転送の効果と代償を示す」とする
- BPoL の本文を読んだ（2026-11-12）。G1 は上の書き方なら崩れない。ただし国内文献（J-STAGE・CiNii）を調べるまでは「調べた範囲では」を付ける
