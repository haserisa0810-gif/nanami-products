---
title: 知識ライフサイクル
kind: operation
status: active
tags: [nanami-products, knowledge, lifecycle]
owner: nanami-products
updated_at: 2026-08-29
source_files: [knowledge/README.md, knowledge/_templates]
canonical_source: [knowledge/README.md]
source_of_truth: true
canonical_scope: knowledge配下の分類、状態遷移、昇格、廃止手順
sensitivity: internal
---

# 知識ライフサイクル

## 状態遷移

```text
draft → review → active → superseded
                  └────→ archived
```

逆向き遷移や`draft`から`active`への飛び越しはしない。後継がある場合は`superseded_by`、
Inboxから昇格した場合は`promoted_to`を記録する。

## 分類

- `inbox/`: 未確認情報、仮説、分類前メモ。`source_of_truth: false`。
- `architecture/`: コード、テスト、docsへの索引。挙動の正本ではない。
- `operations/`: 安全なローカル手順。文書自身の限定手順だけ正本にできる。
- `decisions/`: 採用判断と理由。その決定範囲だけ正本。
- `incidents/`: 再現・確認済みの障害事実と再発防止。
- `after_action/`: 実施後に確認できた結果と学び。

## 昇格条件

1. 根拠となるコード、テスト、既存docsまたは一次資料を`source_files`へ記録する。
2. 秘密、顧客情報、長いログ、他プロジェクトの本文を含まないことをcuratorが確認する。
3. quality auditorまたはユーザーが事実・リンク・正本境界を確認する。
4. chiefが保存先と`source_of_truth`の限定範囲を採用する。
5. operator 1名だけが反映し、リンクとfrontmatterを再検証する。

定期レビューでは`review_due`、正本変更、リンク切れ、重複を確認する。古いが履歴価値のある文書は
`archived`、後継に置き換わった文書は`superseded`にする。本文のコピーで同期しない。
