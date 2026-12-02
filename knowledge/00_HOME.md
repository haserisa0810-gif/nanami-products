---
title: nanami-products 第二の脳 HOME
kind: index
status: active
tags: [nanami-products, knowledge, home]
owner: nanami-products
updated_at: 2026-09-04
source_files: [knowledge/README.md, AGENTS.md]
canonical_source: [knowledge/README.md, AGENTS.md]
source_of_truth: false
sensitivity: internal
---

# nanami-products 第二の脳

## 最初に読む

- [運用と正本境界](README.md)
- [会話での知識利用手順](operations/chat-knowledge-usage.md)
- [AI社員の運用規程](../ops/ai-workforce/README.md)
- [リポジトリ規則](../AGENTS.md)
- [本番安全の正本](../docs/PRODUCTION_SAFETY.md)
- [現在構成の索引](../docs/CURRENT_ARCHITECTURE.md)

## 領域

- [Inbox](inbox/README.md) — 未確認メモの入口
- [Architecture](architecture/README.md) — コード・仕様・テストの正本索引
- [Operations](operations/README.md) — ローカル運用と知識循環
- [Decisions](decisions/README.md) — 意思決定と理由
- [Incidents](incidents/README.md) — 確認済み障害と再発防止
- [After action](after_action/README.md) — 実施後の検証済み学び

## 現在の主要文書

- [AI社員と第二の脳を採用する決定](decisions/2026-08-29_products-agent-brain.md)
- [知識ライフサイクル](operations/knowledge-lifecycle.md)
- [AI社員の知識ループ](operations/agent-knowledge-loop.md)
- [週次ヘルスチェック](operations/weekly-agent-health-check.md)

## テンプレート

- [Inbox template](_templates/inbox.md)
- [Canonical knowledge template](_templates/canonical.md)
- [Decision template](_templates/decision.md)
- [Incident template](_templates/incident.md)
- [After-action template](_templates/after-action.md)

## Obsidian標準検索

```query
path:"inbox" -path:"inbox/README.md"
```

```query
path:"inbox" ([status:review] OR [status:draft]) -path:"inbox/README.md"
```

Dataviewは不要。リンクと検索はObsidian標準機能だけを使う。
