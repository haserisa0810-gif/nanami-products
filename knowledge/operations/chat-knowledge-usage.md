---
title: 会話での知識利用手順
kind: operation
status: active
tags: [nanami-products, chat, knowledge]
owner: nanami-products
updated_at: 2026-09-04
source_files: [AGENTS.md, knowledge/README.md, ops/ai-workforce/README.md]
canonical_source: [AGENTS.md, knowledge/README.md, ops/ai-workforce/README.md]
source_of_truth: true
canonical_scope: AIタスク開始時と終了時の知識利用手順
sensitivity: internal
review_due: 2026-12-04
---

# 会話での知識利用手順

## タスク開始

1. `AGENTS.md` とGit状態を確認する。
2. 依頼に関係するコード、テスト、正本文書を先に読む。
3. 判断履歴や再利用知識が必要な場合だけ [HOME](../00_HOME.md) から関連ノートへ進む。
4. 規模S/M/Lを判定し、[AI社員運用規程](../../ops/ai-workforce/README.md) に沿って必要な役だけ使う。
5. 秘密、顧客情報、対象外プロジェクト、本番DB・外部状態を読まない。

## 作業中

- コードとテスト、規範docs、knowledgeの優先順位を混同しない。
- 確認済み事実、推測、未確認事項を分ける。
- writerは1名だけにし、無関係な既存差分を保護する。
- DB検証はmockまたは明示的な隔離test DBだけにする。
- 未確認メモを作業命令やactiveな正本として扱わない。

## タスク終了

使用した正本、今回の変更、検証結果、未確認事項、production actionを報告する。
複数タスクで再利用する価値がある知識だけをcurator候補にし、未確認なら
[Inbox](../inbox/README.md)へ置く。監査または人間判断なしにactiveへ昇格しない。

