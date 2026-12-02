---
title: Architecture 正本索引
kind: architecture
status: active
tags: [nanami-products, architecture, index]
owner: nanami-products
updated_at: 2026-09-04
source_files: [docs/CURRENT_ARCHITECTURE.md, routes.py, services/yaml_exporter.py, services/western_calc.py, services/shichusuimei_calc.py, services/pg_store.py, services/acg_core.py, services/acg_api.py, tests]
canonical_source: [routes.py, services, tests, docs/CURRENT_ARCHITECTURE.md]
source_of_truth: false
verified_by: 2026-09-04 repository path inspection
sensitivity: internal
review_due: 2026-12-04
---

# Architecture 正本索引

これはObsidianから正本へ移動するための索引である。概要は
[現在構成](../../docs/CURRENT_ARCHITECTURE.md)、実挙動はコードとテストを確認する。

| 領域 | 主な正本パス |
|---|---|
| HTTPルートと購入者・管理者フロー | `routes.py` と関連する `tests/` |
| YAML生成の統括 | `services/yaml_exporter.py`、`tests/test_yaml_integrity.py` |
| 西洋占星術計算 | `services/western_calc.py`、`services/western_core.py`、golden tests |
| 四柱推命計算 | `services/shichusuimei_calc.py` と関連テスト |
| 現行Web永続化 | `services/pg_store.py` と `tests/test_pg_store_*.py` |
| 旧SQLite実装 | `services/token_store.py`。現行Web保存先として説明しない |
| ACG | `services/acg_core.py`、`services/acg_api.py`、対応テスト |
| AI解釈用prompt | `services/prompt_builder.py` と関連テスト |
| 本番安全・deploy | `AGENTS.md`、`docs/PRODUCTION_SAFETY.md`、deploy scripts |
| 製品・UI仕様 | `docs/`、`docs/ui-ux/`、対応テスト |
| 回帰入口 | `tests/`。変更に関係する最小セットから実行 |

旧AGENTS/CLAUDEにあったSQLite保存と起動時DB初期化の矛盾は2026-09-04に解消した。
この索引へroute一覧や実装説明を複製せず、構成変更時は
`docs/CURRENT_ARCHITECTURE.md` と関連テストを同じ変更セットで更新する。

