# 現在構成の索引

最終更新: 2026-09-11（基本設計への参照を追加）  
確認対象: commit `0b283d7a6f` を基点とする作業ツリー

この文書はAIと人間が入口を見失わないための短い索引である。実際の挙動はコードとテストを正本とする。
大きな構成変更と同じ変更セットで更新する。

製品の全体像と運用判断は [基本設計・運用仕様](BASIC_DESIGN.md) を最初に読む。
販売先の扱い、メール検索範囲、アーカイブの目的、保留判断、本番未反映の差分は同書へ集約する。
本書はコードの所在を案内する索引であり、運用方針を別に定義しない。

## サービスと保存

- Web: FastAPI (`routes.py`)
- YAML組立: `services/yaml_exporter.py`
- 西洋占星術: `services/western_calc.py` と Swiss Ephemeris / Moshier fallback
- 四柱推命: `services/shichusuimei_calc.py`
- 現行Web保存層: `services/pg_store.py`
- DB: `DATABASE_URL` で接続する PostgreSQL / Neon、schema `nanami_products`
- `services/token_store.py` は旧SQLite実装であり、現行Webフローの保存先として説明しない

主な保存対象は注文引換状態、生成済みchart、YAML、prompt、関連メタデータである。
詳細なtable・transaction仕様は `services/pg_store.py` と対応テストを確認する。

## 起動とDB初期化

`routes.py` のstartup hookはCloud Runの高速起動のためDB初期化を行わない。
DB初期化は保護された内部経路から明示実行され、必要なtokenまたは`DATABASE_URL`が未設定ならfail-closeする。
「起動時に `init_db()` が自動実行される」という説明は現行仕様ではない。

## 認証

管理画面は `ADMIN_BASIC_USER` と `ADMIN_BASIC_PASSWORD` を使うBasic認証で、未設定時もfail-closeする。
内部DB初期化は別のtokenで保護される。実際の環境変数名と経路は `routes.py` とデプロイ設定を確認し、
値を文書やログへ出力しない。

`config.py` の `ADMIN_PASSWORD` は現在の管理画面Basic認証の正本ではないため、新規実装で依存しない。

## 主要フロー

- 購入者: `/start` → `/redeem` → `/chart/{token}` とYAML / prompt出力
- 管理者: `/admin/yaml/new` → generate → result（Basic認証対象）
- ACG: `/acg`、mundane GeoJSON、personal YAMLからのステートレスGeoJSON
- ヘルスチェック: 外部監視は `/health`。`/healthz` はコンテナ直接確認向け
- Birth Chart Museum / Personal Edition: 詳細は `docs/PERSONAL_EDITION_ACTIVATION.md`、`docs/ui-ux/07_DELIVERY_ARTIFACTS.md` と対応テスト。`personal-edition/README.md` の旧配布構成を現行の商品契約として転記しない

完全なroute一覧は大きく変化しやすいため、この文書へ複製せず `routes.py` とテストから確認する。

## Ephemeris

`.se1` の探索順は `SWEPH_EPHE_PATH`、リポジトリ近傍の `ephe/`、コンテナの `/app/ephe`。
利用できない場合は対応範囲でMoshierへfallbackする。小惑星の外部fallbackは
`services/asteroid_provider.py` と関連環境変数を確認する。

## 安全境界

- 本番・デプロイ: `docs/PRODUCTION_SAFETY.md`
- AI作業規則: `AGENTS.md`
- リリース手順: `README_DEPLOY.md` と `scripts/deploy_candidate.ps1` / `scripts/promote_candidate.ps1`
- 再利用知識: `knowledge/README.md`
