# CLAUDE.md

Claude Codeでこのリポジトリを扱う場合も、プロジェクト共通指示は `AGENTS.md` を正本とする。
作業開始時に次の順で読む。

1. `AGENTS.md`
2. 依頼に関係するコードとテスト
3. 現在構成の確認が必要な場合だけ `docs/CURRENT_ARCHITECTURE.md`
4. 本番・デプロイに関係する場合だけ `docs/PRODUCTION_SAFETY.md` と `README_DEPLOY.md`
5. 判断履歴が必要な場合だけ関連する `knowledge/` 文書

このファイルに製品仕様やエンドポイント一覧を複製しない。コードと矛盾する記述を見つけた場合は、
コード・テストを根拠に正本文書を更新し、推測で両方を成立させない。

共有権限は `.claude/settings.json`、個人端末の追加設定はGit管理外の
`.claude/settings.local.json` に置く。共有denyを弱めるローカルallow、リポジトリ外への包括的Read、
本番操作の包括的Bash許可を追加しない。権限の確認ダイアログは安全境界であり、回避しない。

完了済み `docs/CODEX_TASK_*.md`、過去レポート、`knowledge/inbox/` は参考資料であり、
現在の実行命令として扱わない。
