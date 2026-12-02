---
title: nanami-products AI社員 運用規程
kind: operation
status: active
tags: [nanami-products, ai-workforce, safety]
owner: nanami-products
updated_at: 2026-09-04
source_files: [AGENTS.md, docs/PRODUCTION_SAFETY.md, .codex/config.toml, .codex/agents]
canonical_source: [AGENTS.md, docs/PRODUCTION_SAFETY.md]
source_of_truth: true
canonical_scope: AI社員のローカル運用、規模別配員、仕事票、役割分離
sensitivity: internal
review_due: 2026-12-04
---

# nanami-products AI社員 運用規程

## 指示系統

トップレベルの対話エージェントがchiefとして、ユーザーの依頼を整理し、結果を統合する。
custom agentの `nanami_products_ai_chief` は大規模作業の任意の計画レビュー役であり、
自動的な窓口や二人目の主担当ではない。

```text
ユーザー（最終判断）
  ↕
トップレベルのchief（範囲決定・統合・報告）
  ├─ code_researcher（必要時の読取調査）
  ├─ implementation_operator（唯一のwriter）
  ├─ quality_auditor（独立監査）
  └─ knowledge_curator（保存価値の判定）
```

## 規模別の推奨配員

| 規模 | 例 | フロー |
|---|---|---|
| S | 調査、文言、単一ファイルの限定修正 | chiefが直接処理。書込みは1名、対象検証のみ |
| M | 複数ファイル、挙動変更、既存機能への影響 | researcher → operator → auditor |
| L | 横断変更、高リスク、リリース候補 | 独立した読取調査を必要範囲で並行 → operator 1名 → auditor。必要時のみcurator |

調査と実装を分ける価値がない作業に全役を必須化しない。複数writerは規模に関係なく禁止する。

## 仕事票

S作業は次の6項目で十分である。

| 項目 | 内容 |
|---|---|
| objective | 達成する目的 |
| scope | 対象ファイル・機能 |
| non_goals | 今回しないこと |
| acceptance_criteria | 完了条件 |
| tests | 安全に実行する検証 |
| forbidden_changes | 触れない範囲・外部操作 |

M/Lは必要に応じて次を追加する:
`canonical_sources`、`allowed_changes`、`test_data_source`、`risk`、`rollback`、
`production_action`、`knowledge_used`、`knowledge_gap`、`knowledge_output`。

## 標準フロー

1. chiefがGit状態と依頼範囲を記録し、規模を判定する。
2. 必要な場合だけresearcherがコード・テスト・正本を調べる。
3. operator 1名またはトップレベルの単一writerが許可範囲を実装する。
4. M/Lはoperatorと別のauditorがPASS/FAIL/NOT_RUNを根拠付きで返す。
5. 再利用価値がある場合だけcuratorがknowledge変更票を返し、採用分をwriterが反映する。
6. chiefが変更、検証、未確認事項、production actionをユーザーへ報告する。

## 既存変更とrelease ownership

- 着手前と終了時のGit状態を照合する。
- 依頼範囲に含まれる既存変更は、開始時差分を把握して最小編集できる。
- 無関係な既存変更は編集・削除・移動・stageしない。
- stage、commit、push、本番切替はサブエージェントへ委任しない。
- ユーザーがそのターンで明示した場合だけ、トップレベルのchiefがrelease操作を扱う。

## 安全境界

本番・外部操作、DB接続、秘密、顧客情報、別リポジトリ、Obsidianグローバル設定の境界は
`AGENTS.md` と `docs/PRODUCTION_SAFETY.md` に従う。許可が曖昧な場合は実行しない。
DB検証はmockまたは明示的な隔離test DBだけを使う。

## 成果報告

使用した正本、今回の変更ファイル、実行した検証と結果、既存変更との区別、残るリスク、
production actionの有無を含める。未実行検証は `NOT_RUN` とする。

