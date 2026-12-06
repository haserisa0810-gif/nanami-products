# 西洋占星術 相性鑑定（シナストリー）設計

状態: フェーズ2（計算基盤）実装済み。フェーズ3以降は未実装。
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
- アスペクトは両者の幅を組み合わせて判定し、全域でオーブ内なら `certain`、一部だけなら `possible`（`in_orb_share`・`uncertain_because` つき）。天体ごとに約0.25°間隔の標本で判定する。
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
- 追加購入の元にできるのは `western_basic` / `western_full` / `western_31days_transit_addon` / `western_note_transit_addon`（note トランジットと同じ範囲）で、有効期限内のもの。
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
- 出す条件: `SYNASTRY_ENABLED`、その言語の `SYNASTRY_ADDON_SHOP_URL_*` が設定済み、元にできる商品（基本版・FULL版・トランジット追加・noteトランジット）、注文元が STORES（未設定の古い注文も STORES 扱い）、パーソナル版でない。Etsy・ココナラ・Payhip・Gumroad・note の購入者には出さない（外部販売への誘導になるため）。
- 「この端末で作成した相性鑑定」: 追加購入で作った相性ページを開くと、元の個人鑑定トークンをキーに localStorage へ記録し、カードに一覧表示する。別端末では注文番号の再入力で発行済みページが開く。

### 1人分の処理との分離
- `services/chart_policy.is_synastry_chart` を共通の判定にした。
- `_load_chart_or_404` は相性トークンを404にする（引数は変えず、専用の例外 `_SynastryChartNotFound` で返す。相性ルートは `_load_synastry_or_404` で読む）。`/chart/{token}` のHTMLページだけは `/synastry/{token}` へ303で送る（既存の「発行済みデータを開く」導線が /chart/ を指すため）。
- Chart MCP（`mcp_chart_service._load_chart`）と transit-flight（`load_chart_yaml_text`）も相性トークンを拒否する。トランジット等の追加購入・noteトランジットは、既存の検証で相性YAMLを拒否する（テストで確認）。

### 公開前にSTORES・本番で必要なこと
1. STORES に `[NP-WS]` / `[NP-WSA]` 入りの商品を作る（価格・説明・購入後の案内文に `https://chart.nanami-astro.com/synastry/new` を記載。追加購入版は個人鑑定ページのカードから入る案内）。
2. 本番の環境変数に上の URL と `SYNASTRY_ENABLED=1` を設定する。
3. 候補リビジョン（0%）で動作確認 → 切り替え。
