---
title: AI社員の知識ループ
kind: operation
status: active
tags: [nanami-products, ai-workforce, knowledge-loop]
owner: nanami-products
updated_at: 2026-08-29
source_files: [ops/ai-workforce/README.md, knowledge/operations/knowledge-lifecycle.md]
canonical_source: [ops/ai-workforce/README.md, knowledge/operations/knowledge-lifecycle.md]
source_of_truth: true
canonical_scope: AI社員の作業結果を第二の脳へ反映するローカル手順
sensitivity: internal
---

# AI社員の知識ループ

```text
ユーザー → chief → researcher → operator → auditor → chief
                                              ↓ PASS
                                        curator（変更票）
                                              ↓ chief採用
                                        operator（単独反映）
                                              ↓ auditor再確認
                                       chief → ユーザー
```

researcherは正本とknowledge gapを返し、operatorは仕事票の許可範囲だけを実装する。
auditorは実装者から独立してPASS/FAILを返す。curatorは知識の再利用価値、分類、根拠、
重複、鮮度、機微情報を判定するが編集しない。chiefが採用した変更票だけoperatorが反映する。

各結果には、使用正本、変更ファイルまたは読取範囲、検証、学び、未確認事項、既存変更保護、
production actionを含める。本番操作・外部操作・DB操作はこのループへ含めない。必要になった場合は
ユーザーへエスカレーションし、別の明示判断を待つ。
