# 西洋占星術 相性鑑定（シナストリー）設計

状態: 相性鑑定の計算・入力・表示・販売導線を本番反映済み（2026-12-11）。稼働コードは `f1c8cc32ea`、リビジョンは `nanami-products-00613-xik`。以下の過去段階の未実施記録は、末尾の本番切替記録で更新する。
基点: 本番系列 `d40c053`（`codex/note-transit-2026-11`）。ブランチ `claude/western-synastry`。

実際の挙動はコードとテストを正本とする（`services/synastry_calc.py`、`services/synastry_yaml.py`、`tests/test_synastry_calc.py`）。

## 決定事項（2026-12-06 ユーザー承認）

| 項目 | 決定 |
|---|---|
| 商品 | 単体 `NP-WS`（`western_synastry`）と既存購入者向け `NP-WSA`（`western_synastry_addon`）。内部種別を分け、割安な追加版を単体として使い回せないようにする |
| 価格 | 既存購入者向けを少し割安にする。金額・販売URLはコードに書かない（環境変数で言語別に設定し、未設定なら導線を隠す） |
| 販売先 | STORES。見せ方は別途検討。Etsy由来の鑑定ページにはSTORES購入リンクを出さない（Etsy規約） |
| お相手の出生時刻 | 3択：分からない（初期値）／だいたい分かる（既存の午前・午後・夜）／分かる |
| 出生地不明 | 国・タイムゾーンの選択を必須にする。ハウス・ASC・MCは計算しない |
| 関係性・相談テーマ | ブラウザ内（localStorage）だけに保存。サーバーへ書く経路を作らない |
| オーブ | 既存の出生図ルール（`western_core.ORB`）をそのまま使う。強さを tight（≦2°）・medium（≦4°）・wide に分ける |
| 対象天体 | 10天体＋ASC・MC（時刻 exact かつ出生地判明の人だけ）。ノード・キロン・リリス・小惑星は対象外 |
| シナストリーチャート | 初期リリースに含める |
| 有効期限 | 発行から365日（`CHART_EXPIRES_DAYS`）。経路Aでは元の鑑定URLが発行時点で有効であること |

## 計算方針

- 位置は既存の `calc_western_from_payload` を個人鑑定と同じ入力形で呼ぶ。時刻 exact の人の位置・ハウス・ASC/MCは個人鑑定YAMLと一致する（テストで確認）。
- 時刻の幅：不明は当日 00:00〜23:59、推定は既存の時間帯（例 午前 06:00〜11:59）。30分ごとに計算し、星座の変わり目は1分単位で求める。
- 幅のある天体は `status: range`。仮の正午値（度数・経度）をYAMLに出さない。星座が変わる場合は `sign_candidates`（時刻の区切りと割合つき）。
- アスペクトは両者の幅を組み合わせて判定し、全標本の組み合わせでオーブ内なら `certain`、一部だけなら `possible`（`in_orb_share`・`uncertain_because` つき）。30分ごとの計算標本を間引かず、両者の全組み合わせで判定する。これは標本上の判定であり、連続する全時刻を保証するものではない。
- ハウスの重ね合わせは、ハウスの持ち主が時刻 exact かつ出生地判明の場合だけ。客側の幅でハウスが変わる天体は `house_candidates`。
- 天王星・海王星・冥王星どうしのアスペクトは `generational: true`。

## データ構造と保存

- YAMLは `nanami-products-synastry-v1`。トップに `systems` と `input` を持たないため、1人用の既存処理（トランジット追加の元データ判定など）は自然に拒否する（テストで確認）。
- 保存は既存 `charts` 表に新しい商品種別で1行（フェーズ4）。DDL不要。charts には利用者向けの UPDATE 経路がなく、出生データを書き換える API も作らない。
- 単一人物用ルート（`/chart/{token}` 配下、MCP、transit-flight、note特典、追加購入の元URL）は相性用トークンを拒否する（フェーズ4）。

## 運営側の訂正

入力ミスは既存の管理者 `reset_once` で同じ注文番号の再発行を許可する。別のお相手への差し替えに使わないことを運用ルールとする。旧URLは残る。

## 画面とルート（フェーズ3）

既存ルートは変更せず、`/synastry/` 配下だけで完結させる。実装は `routes.py` 末尾の相性鑑定セクション。

| ルート | 内容 |
| --- | --- |
| `GET /synastry/new` | 入力フォーム。`?from=<個人鑑定トークン>` で追加購入（依頼者は購入済みデータから引き継ぎ・表示のみ） |
| `POST /synastry/new` | 注文確認 → 計算 → 保存 → `/synastry/{token}` へ303 |
| `GET /synastry/{token}` | 相性鑑定ページ（RELATIONSHIP COMPANION・シナストリーチャート・YAML） |
| `GET /synastry/{token}.yaml` / `/chart.svg` / `/prompt.txt` | データ取得 |

- 入力フォームは環境変数 `SYNASTRY_ENABLED` が真のときだけ開く。商品登録（フェーズ4）前に本番で誤って受け付けないため。発行済みページはフラグに関係なく有効期限内なら表示する。
- 発行後の変更経路は無い（`/synastry/{token}` への POST/PUT/PATCH/DELETE は405。テストでルート一覧を固定）。追加購入では POST された依頼者の値を使わず、必ず購入済み鑑定から読み直す。
- `/synastry/*` は相性鑑定以外のトークンを404にする。逆方向（`/chart/{token}` が相性鑑定トークンを拒否する）はフェーズ4で入れる。
- 追加購入の元にできるのは、1人分の西洋占星術の出生図を持つ鑑定で、有効期限内のもの。基本版 `western_basic`、基本版＋小惑星 `western_asteroids`、基本版＋トランジット `western_transit`、FULL版 `western_full`、追加版 `western_asteroids_addon` / `western_31days_transit_addon` / `western_long_term_transits_addon` / `western_note_transit_addon`。商品種別の記録がない古い鑑定は、出生図（`western_natal`）を含むものだけ。判定は `synastry_service.is_base_chart`（カードとフォームで共通）。
- タイムゾーンは既存フォームと同じ一覧＋「その他（手入力）」。出生地不明のときは国・地域の選択が必須で、初期値は空（自動で日本を選ばない）。
- 関係性・相談テーマはブラウザの localStorage（`nanami-synastry:<token>`）にだけ保存し、サーバーへ送らない。AIへの指示文の `{{RELATIONSHIP}}` / `{{THEME_BLOCK}}` はブラウザで埋める（サーバー側の同等処理は `fill_prompt`）。
- 地図の目印は画像不要の circleMarker（`static/vendor/leaflet/images/` が無いため。既存フォームの目印画像404は既存の問題で、今回は触っていない）。
- ログには注文番号・トークン先頭8文字・商品種別だけを出し、出生情報や名前は出さない（テストで確認）。

### 言語

日本語・英語・スペイン語・ドイツ語の4言語すべてでフォームとページを用意した。購入導線（商品ページへのリンク）はフェーズ4で、言語ごとに環境変数でURLが設定されたときだけ表示する。

## 販売・導線（フェーズ4）

### 商品コード
- `NP-WS` → `western_synastry`（単体。2人とも入力）
- `NP-WSA` → `western_synastry_addon`（既存購入者向け。依頼者は購入済みの鑑定から引き継ぐ）
- STORES の商品名には `[NP-WS]` / `[NP-WSA]` を必ず含める（通知メールからの商品判定に使う）。
- 追加購入フォームでは NP-WS の注文も受け付ける（高い方を買った人を断らない）。単体フォームで NP-WSA の注文は受け付けない（価格差のため）。

### 環境変数（すべて任意。未設定ならその導線を出さない）
| 変数 | 用途 |
| --- | --- |
| `SYNASTRY_ENABLED` | 入力フォーム（/synastry/new）と個人鑑定ページのカードを有効にする |
| `SYNASTRY_SHOP_URL_{JA,EN,ES,DE}` | 単体版の商品ページ。単体フォームの「注文番号がまだの方は」リンク |
| `SYNASTRY_ADDON_SHOP_URL_{JA,EN,ES,DE}` | 追加購入版の商品ページ。追加フォームのリンク。**未設定の言語では個人鑑定ページのカード自体を出さない** |
| `SYNASTRY_UPSELL_BASIC_URL_{...}` / `SYNASTRY_UPSELL_FULL_URL_{...}` | 相性鑑定ページ下部「もう少し深く知りたい方へ」の個人鑑定 基本版・FULL版リンク |

URL は `https://` で始まるものだけ使う。価格はコードにも画面にも持たない（商品ページ側で表示）。

### 個人鑑定ページのカード
- 位置は Chart Companion の下、詳細データの上。カードのボタンは同じサイト内の `/synastry/new?from=<トークン>` へ行き、購入リンクはフォーム側にだけ置く（個人鑑定ページから外部へ直接リンクしない）。フォームと相性ページは Referrer-Policy: no-referrer、外部リンクは rel="noopener noreferrer"。
- 出す条件: `SYNASTRY_ENABLED`、その言語の `SYNASTRY_ADDON_SHOP_URL_*` が設定済み、元にできる鑑定（上の `is_base_chart`。基本版とその派生・FULL版・各追加版）、注文元が STORES（未設定の古い注文も STORES 扱い）、パーソナル版でない。Etsy・ココナラ・Payhip・Gumroad・note の購入者には出さない（外部販売への誘導になるため）。
- 「この端末で作成した相性鑑定」: 追加購入で作った相性ページを開くと、元の個人鑑定トークンをキーに localStorage へ記録し、カードに一覧表示する。別端末では注文番号の再入力で発行済みページが開く。

### 1人分の処理との分離
- `services/chart_policy.is_synastry_chart` を共通の判定にした。
- `_load_chart_or_404` は相性トークンを404にする（引数は変えず、専用の例外 `_SynastryChartNotFound` で返す。相性ルートは `_load_synastry_or_404` で読む）。`/chart/{token}` のHTMLページだけは `/synastry/{token}` へ303で送る（既存の「発行済みデータを開く」導線が /chart/ を指すため）。
- Chart MCP（`mcp_chart_service._load_chart`）と transit-flight（`load_chart_yaml_text`）も相性トークンを拒否する。トランジット等の追加購入・noteトランジットは、既存の検証で相性YAMLを拒否する（テストで確認）。

### 公開前にSTORES・本番で必要なこと
1. STORES に `[NP-WS]` / `[NP-WSA]` 入りの商品を作る（価格・説明・購入後の案内文に `https://chart.nanami-astro.com/synastry/new` を記載。追加購入版は個人鑑定ページのカードから入る案内）。
2. 本番の環境変数に上の URL と `SYNASTRY_ENABLED=1` を設定する。
3. 候補リビジョン（0%）で動作確認 → 切り替え。

## 回帰確認（フェーズ5）

### 既存出力の比較
本番系列 d40c053 と本ブランチで、同じ見本チャート5件（基本版STORES・基本版Etsy・FULL版・四柱推命・出生時刻不明）と主要ページ計123URLを、同じ条件（`SYNASTRY_*` 未設定・ASSET_VERSION固定・DBなし）で取得して比べた。対象は個人鑑定ページ4言語、各YAML（natal/小惑星/トランジット/detail/長期）、prompt.txt、SVG、年選択、ACGアプリ、download.zip（中身のハッシュ）、手帳AI、トップ・申込・redeem・start・type・各ツールページ。

結果: 本文・ステータス・主要ヘッダー（X-Robots-Tag、Referrer-Policy、Cache-Control、Location）がすべて一致。最初の比較で出た差分（カード用ブロックの空行2行、無効時 `/synastry/new` の404本文）は、無効時に本番と同じ出力になるよう直した。

### 受入条件と確認方法
| 受入条件 | 確認 |
| --- | --- |
| 既存の基本版・FULL版・四柱推命、AI連携・YAML・PDF・手帳、多言語 | 上の比較（無効時は本番と同一）＋既存テスト全件 |
| 発行済みURLが使える | 同上（`/chart/{token}` 系は相性トークン以外で挙動不変） |
| 既存購入者は本人情報を再入力せずに作成 | `test_addon_issue_locks_the_requester_to_the_purchased_chart` ほか |
| 新規購入者は相性鑑定のみ購入 | `test_standalone_issue_saves_a_synastry_chart_and_opens_its_page` |
| 時刻判明／片方不明／両方不明 | ルートテスト、`test_both_birth_times_unknown_can_be_issued` |
| 不確実な位置・アスペクトを確定扱いしない | 同上（月のアスペクトは possible、ASC/MC・ハウスは計算しない） |
| 発行後に出生データを変更できない（API直叩き含む） | `test_issued_synastry_has_no_update_path`、`test_reposting_a_used_order_never_changes_the_saved_pair`、`test_reposting_a_used_addon_order_keeps_its_base_chart` |
| 関係性・テーマを変えられ、サーバーへ送らない | `test_relationship_and_theme_stay_in_the_browser`、`..._can_change_for_the_same_pair` |
| 鑑定モード・相談モード | prompt.txt の両モードのテスト、ブラウザ確認 |
| 個人鑑定への案内 | `test_card_on_the_personal_chart_page`、`test_upsell_only_when_configured` |
| PC・スマートフォン | ローカルのプレビュー（DBなし）で 1280×800 と 375×812 を確認。横スクロールなし |

### リリース手順（未実施。各段階で明示の承認が必要）
1. ブランチ `claude/western-synastry` を push する（デプロイガードは upstream と一致していることを要求する）。
2. デプロイは `.venv` のあるクローンから行う（`scripts/deploy_candidate.ps1` はリポジトリ直下の `.venv` を使う。この作業用 worktree には無い）。実行前に本番リビジョンのコミットが HEAD の祖先であることを確認する（d40c053 は祖先であることを確認済み。本番がその後更新されていないかは Cloud Run の現行リビジョンで確認する）。
3. 候補版（0%）を作る。環境変数は現行リビジョンから引き継がれるため、`SYNASTRY_ENABLED` 未設定なら候補版は本番と同じ見た目で、相性機能は閉じたまま。既存機能のスモークテストはこの状態で行う。
4. 相性機能を開ける段階（STORES商品の作成、`SYNASTRY_ENABLED` と各URLの設定）は、本番設定の変更として別に承認を受けて行う。


### 2026-12-11 有効化前の不確実性判定修正（ローカル検証用・本番未反映）

中間の計算標本を間引くと、逆行への転換点などでオーブ境界をまたぐ点を失い、
`possible` を `certain` にしたり、成立する可能性のある配置を落とすことがあった。
アスペクト判定には全標本を使い、未知時刻・概算時刻、A/B両方向について
合成データの回帰テストを追加した（`tests/test_synastry_calc.py`）。
既存の30分間隔・10天体・オーブ・出生図エンジン・保存方法は維持する。
本番の環境変数3件は調査時点で未設定。修正のcommit/push・候補検証・本番切替は未実施。


#### 公開商品と設定予定値（2026-12-11確認）

EdgeのSTORES管理画面と購入者向け公開ページで、両方の公開状態・商品名のコード・
価格・案内PDF名・カートボタンを確認した。STORES側への書込みは行っていない。

| 環境変数 | 設定予定値 |
| --- | --- |
| `SYNASTRY_SHOP_URL_JA` | `https://nanami-astro.stores.jp/items/6b16144647d1925838a7cc27` |
| `SYNASTRY_ADDON_SHOP_URL_JA` | `https://nanami-astro.stores.jp/items/6b1614ec6f43d6ede40b8113` |
| `SYNASTRY_ENABLED` | `1` |

通常版 `[NP-WS]` は1,880円、追加版 `[NP-WSA]` は800円。
追加版は西洋個人鑑定の基本版・FULL版と、コード上で対象となる派生版から利用する。
四柱推命単体の結果は元データの対象に含まれない。

本番は `nanami-products-00609-kat` に100%配信、同リビジョンと旧 `00606-lub` に候補タグが残る。
サービス単位と当該2リビジョンの最小数指定はなく、既定の0である。
本番 `/health` は200、`/synastry/new` は404。設定名の一覧で相性用3変数が未設定と確認した。
環境変数全体の値は取得・記録せず、DBへ直接接続していない。

8ケースの回帰テストは修正前すべて失敗し、修正後は相性関連5ファイルの131テストが成功。
既存の両者時刻不明・10秒以内のテストも成功した。独立した静的レビューと
`git diff --check` は成功。全テスト・実Cloud Run候補・購入者カードの本番確認は未実施。
この系列には `scripts/check_agent_governance.py` が存在しないため、その検証は未実行。

次の段階は修正のcommit/push承認を受け、標準スクリプトで0%候補を作ること。
サービス・リビジョン両方の最小インスタンス数は0を明示し、上記3変数を設定した候補で
入力ページ・2つの購入リンク・対象カードの表示と対象外条件を検証する。
本番切替は候補確認後の別承認で行い、切替前の100%配信先を復旧先として記録する。


#### 2026-12-11 候補版作成の承認

ユーザーが修正のcommit・pushと、上記3設定を持つ0%候補版の作成・確認を承認した。
候補スクリプトに `-EnableSynastry`、`-SynastryShopUrl`、`-SynastryAddonShopUrl` を追加し、
両URLの形式を検証してから、`--update-env-vars` で3変数だけを追加・更新する。
既存変数を消す `--set-env-vars` / `--env-vars-file` は使わない。
候補とサービスの最小インスタンス数は両方0を明示する。
候補取得とpromoteガードの照会は `status.traffic` だけに限定し、秘密値を含む環境変数は取得しない。
既存のclean・push済みガード、全テスト実行、0%候補、本番切替の別承認は維持する。
本番切替の承認はまだ受けていない。


### 2026-12-11 本番有効化完了（12:43 JST確認）

ユーザーの本番切替承認を受け、標準 `promote_candidate.ps1` で
`nanami-products-00613-xik`（コード `f1c8cc32ea20e2bd5ea556855f38301296ac0cf9`）へ100%切替した。
候補リビジョンの3環境変数は上記の商品URL2件と `SYNASTRY_ENABLED=1` に一致することを確認済み。
他の環境変数を消す操作は行っていない。

- リリース前の全テスト: 2,600成功、87スキップ、181 subtests成功。
- 正式ドメインの相性入力4言語が200、日本語の購入リンクが通常版の商品URLと一致。
  未設定言語では日本語商品のリンクを表示しない。
- 正式ドメインのhealth・start・西洋基本版/FULL版・四柱推命の入力ページが200。
- `spec.traffic` と `status.traffic` は新リビジョン100%で一致。
  generation/observedGenerationは614で一致し、Ready/RoutesReady/ConfigurationsReadyはTrue。
- サービスと、タグ・配信参照のある00606-lub/00609-kat/00613-xikの最小インスタンス数はいずれも0。
- 対象購入者カードの条件は隔離した自動テストで確認済み。実購入注文の引換・新規発行や
  顧客データの取得、本番DBへの直接接続・手動操作は行っていない。
- 復旧先は直前の `nanami-products-00609-kat`。必要時は改めて対象と承認を確認する。

この運用記録の更新は文書のみであり、実行中コンテナのコードは上記f1c8cc32eaである。
