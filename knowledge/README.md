---
title: nanami-products 第二の脳 運用境界
kind: index
status: active
tags: [nanami-products, knowledge, governance]
owner: nanami-products
updated_at: 2026-09-04
source_files: [AGENTS.md, docs/PRODUCTION_SAFETY.md]
canonical_source: [AGENTS.md, docs/PRODUCTION_SAFETY.md]
source_of_truth: false
sensitivity: internal
---

# 第二の脳の目的と境界

`knowledge/`は、nanami-productsで複数タスクに再利用する索引、判断理由、手順、
確認済みの学びをGit管理するObsidian Vault候補である。コードや既存仕様の複製庫ではない。

## トピック別の正本優先順位

| 情報 | 優先する正本 | knowledgeの扱い |
|---|---|---|
| 実際の挙動・計算結果 | コードとテスト | 索引、検証日、制約だけ。`source_of_truth: false` |
| 規範仕様・公開API契約 | 既存`docs/`と明示仕様 | 正本パスと判断理由だけ |
| 本番安全・デプロイ条件 | `AGENTS.md`、`docs/PRODUCTION_SAFETY.md` | 要約で上書きせずリンクする |
| 意思決定の理由 | `knowledge/decisions/` | その決定範囲だけ正本 |
| 障害・実施後の学び | `knowledge/incidents/`、`knowledge/after_action/` | 確認済み事実と再発防止の範囲だけ正本 |
| 一時メモ・未確認情報 | `knowledge/inbox/` | 正本ではない |

衝突時は上表の既存正本を優先する。`status: active`でも、knowledge内のコード説明が
コード・テスト・既存docsを上書きすることはない。実挙動はコードとテスト、本番安全は
`AGENTS.md`と`docs/PRODUCTION_SAFETY.md`を優先する。

## 保存するもの

- 主要データフロー、API、保存、計算、テストへの短い索引
- 複数タスクで再利用する判断理由と確認済み前提
- 安全なローカル開発・テスト・候補版検証の準備手順
- 確認済みの障害、原因、修正、再発防止、実施後の学び

## 保存しないもの

- コード、テスト、既存docsの本文や長い要約
- 一時テスト出力、スタックトレース、ビルド成果物
- 注文番号、メール、出生情報、発行トークンなどの顧客情報
- APIキー、DB接続文字列、Cookie、credential、秘密環境変数値
- 未確認の会話要約を確定ルール化したもの
- 別clone、nanami-content、旧Obsidian、他ブランドの内容

## Frontmatterと状態

`knowledge/` 配下の全Markdownは `title`、`kind`、`status`、`tags`、`owner`、`updated_at`、
`source_files`、`canonical_source`、`source_of_truth` を持つ。状態遷移は
`draft → review → active → superseded` または `active → archived` だけ。
`source_of_truth: true`は、その文書自身が決定、障害記録、運用手順の正本である限定範囲だけで使う。
activeな運用・決定文書には原則 `review_due` を付け、期限時にコード・テスト・正本と再照合する。

## Vault登録

Vault候補は `C:\Users\haser\dev\nanami-products\knowledge`。今回は登録しない。
ユーザーが別ターンで明示した場合だけ、通常の対象
`C:\Users\haser\AppData\Roaming\obsidian\obsidian.json` をOneDrive外へバックアップし、
既存Vaultを保持したまま登録する。ローカル設定 `knowledge/.obsidian/` はGit管理しない。
