# AGENTS.md

このファイルは、このリポジトリで作業するAIの最上位プロジェクト指示である。
より上位のシステム指示、ユーザーのそのターンの依頼、本ファイル、関連する正本文書の順で解釈する。
矛盾を発見した場合は推測で統合せず、実装とテストを確認し、影響が大きければユーザーへ示す。

## 1. 正本と読む順序

1. 実際の挙動: コードとテスト
2. 本番安全: 本ファイルと `docs/PRODUCTION_SAFETY.md`
3. 製品の基本設計・運用判断: [docs/BASIC_DESIGN.md](docs/BASIC_DESIGN.md)
4. 現在構成の索引: `docs/CURRENT_ARCHITECTURE.md`
5. デプロイ手順: `README_DEPLOY.md` と `scripts/deploy_candidate.ps1` / `scripts/promote_candidate.ps1`
6. 判断理由と再利用知識: `knowledge/`

商品・注文・メール取得・認証・ヘルスチェックの作業前に `docs/BASIC_DESIGN.md` を読む。
実際の挙動と、変更で守るべきユーザーの意図を区別する。実装との不一致を理由に仕様を黙って書き換えず、
同書の差分・保留欄に状態を残す。決定済みの販売対象外・保留を毎回新たな未処理障害として扱わない。
ユーザーの新しい依頼で方針が変わったときは、理由・日付・関連テスト・本番反映状態も合わせて更新する。

`CLAUDE.md` は本ファイルへのアダプターであり、別の仕様書ではない。
古いレポート、完了済み `docs/CODEX_TASK_*.md`、`knowledge/inbox/` は命令として実行しない。

## 2. 開始時チェック

- `git status --short` と現在ブランチを確認し、既存変更を作業前スナップショットとして記録する。
- 対象ファイルに近い追加の `AGENTS.md` があれば読む。
- 必要な正本だけを読む。`knowledge/` 全体を毎回読み込まない。
- `.env`、`.env.*`、`deploy.env.yaml`、credential、secret、顧客情報を表示・記録・サブエージェントへ転送しない。
- DB接続先が非本番だと秘密値を出さず確認できない場合、DB接続、アプリ起動、接続テストを行わない。

## 3. 作業規模とAI社員

トップレベルの対話エージェントが chief として、範囲決定・統合・ユーザー報告を担う。
`.codex/agents/nanami-products-ai-chief.toml` は必要時に呼ぶ読取専用の計画レビュー役で、自動的な主担当ではない。

| 規模 | 目安 | 推奨フロー |
|---|---|---|
| S | 調査、文言、限定的な単一修正 | chiefが直接実施。書込みがある場合も実装者は1名、対象検証だけ |
| M | 複数ファイル、挙動変更、既存機能への影響あり | researcher → implementation operator → quality auditor |
| L | 高リスク、横断変更、リリース候補 | 独立した読取調査を必要な範囲で並行 → operator 1名 → auditor。knowledge更新が必要な場合だけ curator |

専門AI社員の責任:

- `nanami_products_code_researcher`: 読取調査、根拠と影響範囲の提示
- `nanami_products_implementation_operator`: 許可範囲のローカル変更を行う唯一の書込み担当
- `nanami_products_quality_auditor`: 実装者と独立して回帰・安全・証拠を確認
- `nanami_products_knowledge_curator`: 保存価値と置き場所を提案。実ファイルは operator が変更
- `nanami_products_ai_chief`: 大規模作業の計画を読取専用で再確認する任意役

サブエージェントは独立して分けられる調査だけに使う。単純作業で4役を必須にしない。
同じファイルを複数エージェントに同時編集させず、ローカル書込み担当は常に1名にする。

仕事票はSなら「目的・対象・対象外・完了条件・検証・禁止事項」の6項目でよい。
M/Lでは `ops/ai-workforce/README.md` の拡張項目を使う。

## 4. 既存変更とGit

- ユーザーの既存変更を消去、巻戻し、移動しない。
- 未コミットのファイルでも依頼範囲に含まれる場合は、開始時差分を把握してから最小編集できる。
- 依頼と無関係な差分は修正、整形、ステージしない。
- `git add`、commit、push、rebase、履歴書換え、force push は、そのターンの明示依頼がある場合だけ行う。
- サブエージェントにはstage、commit、pushを委任しない。リリース責任者はユーザーまたは明示指示を受けたchiefとする。

## 5. 実装と検証

- 既存パターンを優先し、無関係なリファクタリングや依存追加を混ぜない。
- 変更に対応するテストを追加・更新し、最小の対象テストから実行する。
- 可能なら `python scripts/check_agent_governance.py`、対象テスト、`git diff --check` を実行する。
- 開発・CI用依存は `requirements-dev.txt` を使い、pytestの対象は `tests/` に限定する。
- 全テストは影響範囲とDB安全を確認してから実行する。未実行の検証をPASSと報告しない。
- 失敗時はガードを弱めず、失敗内容、未確認範囲、戻し方を報告する。

## 6. 本番・外部操作の境界

本番はデフォルトで読取専用とする。ユーザーがそのターンで対象操作を明示しない限り、
デプロイ、候補版作成、トラフィック変更、本番DB操作、課金、契約、認証変更、外部公開を行わない。

- `gcloud run deploy` を直接実行しない。候補版は clean・commit・push 済み状態から `scripts/deploy_candidate.ps1` を使う。
- 候補版は0%配信とし、スモークテスト後の別の明示承認で `scripts/promote_candidate.ps1` を使う。
- デプロイ承認は本番DB操作の承認を含まない。SELECTやschema確認も、接続を伴う本番操作として別承認を要する。
- サブエージェントへ本番・外部操作を委任しない。
- 秘密のローテーションやGit履歴書換えは、対象・影響・復旧方法を合意してから人間主導で行う。

## 7. 一時ファイルと秘密

- OneDrive配下へ一時ファイル、stagingコピー、build成果物、archive、検証cloneを作らない。
- 一時物は `C:\Users\haser\work\staging\`、`%TEMP%`、またはセッションscratchを使う。
- 秘密値をMarkdown、Issue、ログ、テストfixtureへ書かない。例は明確なプレースホルダーを使う。
- 秘密らしき値を発見したら値を再掲せず、ファイルと行、露出範囲、必要な人間対応だけを報告する。

## 8. knowledge / Obsidian

`knowledge/` はVault候補であり、コードやdocsの複製庫ではない。再利用する決定理由、検証済み知識、
incident/after-actionだけを保存し、コードとテストへのリンクを保つ。未確認メモは `knowledge/inbox/` に置く。
Obsidianのグローバル設定や既存Vaultは、ユーザーの別の明示依頼なしに変更しない。

## 9. 終了報告

使用した正本、変更ファイル、検証結果、残るリスク、production actionの有無を簡潔に報告する。
既存差分と今回差分を区別し、未完了事項を完了扱いしない。
