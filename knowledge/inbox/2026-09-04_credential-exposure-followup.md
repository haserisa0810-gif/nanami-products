---
title: 過去の平文資格情報への対応
kind: security-followup
status: draft
tags: [nanami-products, security, credentials, git-history]
owner: nanami-products
updated_at: 2026-09-04
source_files: [report.md, .claude/settings.json, .claude/settings.local.json]
canonical_source: [report.md]
source_of_truth: false
sensitivity: confidential
---

# 過去の平文資格情報への対応

## 確認済み事実

- 追跡済みMarkdownに資格情報らしき平文が含まれていた。
- 現行ツリーの本文はサニタイズ済みである。
- Git履歴とリモートに残っている可能性があるため、現行ファイルの修正だけでは対応完了にならない。

値そのものはこの文書へ記録しない。
commit前の `git diff report.md` は削除行として旧値を表示し得るため、diffをIssue、CIログ、
チャット、画面共有へ貼らない。

## 人間の承認が必要な対応

1. 対象サービス側で、該当し得る資格情報を失効・再発行する。
2. 利用箇所をSecret Managerまたはローカルの非追跡環境変数へ切り替える。
3. 共同利用者への影響を確認したうえで、Git履歴を書き換えるか判断する。
4. 書換えを行う場合は、全cloneの再同期方法とforce pushの時間帯を先に合意する。
5. ローテーション後に最小権限と監査ログを確認し、この文書を`review`へ進める。

## 完了条件

- 古い資格情報が失効済み。
- 新しい資格情報がGit管理外にある。
- 履歴対応の実施または見送り理由が記録されている。
- 値を出力しない秘密検査がCIで成功する。

外部サービスのローテーション、Git履歴書換え、force pushは、この文書だけを根拠にAIが自動実行してはならない。
