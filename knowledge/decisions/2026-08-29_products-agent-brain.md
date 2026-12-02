---
title: nanami-products専用AI社員と第二の脳を採用する
kind: decision
status: active
tags: [nanami-products, ai-workforce, obsidian, knowledge]
owner: nanami-products
updated_at: 2026-09-04
source_files: [AGENTS.md, docs/PRODUCTION_SAFETY.md, .codex/config.toml, .codex/agents, ops/ai-workforce/README.md]
canonical_source: [AGENTS.md, docs/PRODUCTION_SAFETY.md]
source_of_truth: true
canonical_scope: 3層AI組織、single-writer、repo内knowledge Vaultを採用した判断と理由
sensitivity: internal
verified_by: 2026-09-04 agent instruction health check
review_due: 2026-12-04
---

# nanami-products専用AI社員と第二の脳を採用する

## 決定

ユーザーを最終意思決定者、トップレベルの対話エージェントを通常窓口のchief、4名の専門AI社員を
必要時に使う組織を採用する。custom agentの `nanami_products_ai_chief` は大規模作業の任意の
計画レビュー役とする。ローカル書込みは
`nanami_products_implementation_operator` 1名だけに限定し、調査、品質監査、知識整理、統括は
読取専用とする。第二の脳はリポジトリ内の`knowledge/`へ置き、Obsidian Vault登録は別の明示依頼まで行わない。

## 理由

- 調査、実装、監査、知識整理の責任を分け、実装者の自己確認だけに依存しない。
- single-writerで並列書込み競合と既存変更の混入を避ける。
- コード・テスト・docsを正本として保ち、再利用可能な判断と学びだけを近接管理する。
- 本番、DB、秘密、顧客情報、外部操作を専門AI社員から隔離する。

## 採らない方式

- 複数AI社員による同時書込み。
- chief自身が調査・実装・監査・整理を抱え込む方式。
- 既存コード・docsをknowledgeへ一括複製する方式。
- この段階でObsidianのグローバル設定や既存Vaultを変更する方式。

## 影響と見直し条件

S作業は6項目の簡易票、M/L作業は最大15項目の拡張票を使う。M/Lでは実装者とは別の独立監査を行い、
curatorは再利用知識が生じる場合だけ変更票を作る。
Codexのagent設定仕様、権限モデル、リポジトリの正本構成が変わった場合は見直す。
本決定はコード挙動、本番手順、製品仕様の正本ではない。
