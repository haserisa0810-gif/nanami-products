---
title: AI社員と第二の脳の週次ヘルスチェック
kind: operation
status: active
tags: [nanami-products, ai-workforce, health-check, obsidian]
owner: nanami-products
updated_at: 2026-09-04
source_files: [AGENTS.md, CLAUDE.md, .codex/agents, .claude/settings.json, knowledge, scripts/check_agent_governance.py]
canonical_source: [AGENTS.md, scripts/check_agent_governance.py]
source_of_truth: true
canonical_scope: AI指示・権限・knowledge構造の定期点検手順
sensitivity: internal
review_due: 2026-12-04
---

# AI社員と第二の脳の週次ヘルスチェック

所要時間の目安は5〜10分。アプリ本体の本番接続は行わない。

## 自動チェック

```powershell
python scripts/check_agent_governance.py
git diff --check
```

## 人間が見る項目

- [ ] `AGENTS.md`、`CLAUDE.md`、`docs/CURRENT_ARCHITECTURE.md` に同じ事実の矛盾がない
- [ ] `.codex/agents/` のwriterが1種類だけで、各役の禁止範囲が維持されている
- [ ] `.claude/settings.local.json` に包括的なrepo外Read、本番、認証、削除のallowが増えていない
- [ ] Inboxのdraft/reviewを確認し、放置・重複・秘密混入を処理した
- [ ] `review_due` を過ぎたactive文書をコード・テストと再照合した
- [ ] 完了済みタスク文書が現在の実行命令に見えない
- [ ] CIの直近結果と未実行テストを確認した

## 異常時

値を表示せず、対象ファイル、行、影響、必要な人間判断を記録する。
denyや検査を弱めて通さず、原因を直す。資格情報、Git履歴、本番に関わる対応は別の明示承認へ分離する。

