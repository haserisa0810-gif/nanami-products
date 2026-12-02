---
title: Cloud Runのタグ付き旧revisionとmin instance重複設定の整理
kind: incident
status: active
tags: [nanami-products, cloud-run, production, min-instances, revision-tags]
owner: nanami-products
updated_at: 2026-09-02
source_files: [AGENTS.md, docs/PRODUCTION_SAFETY.md]
canonical_source: [knowledge/incidents/2026-09-02_cloud-run-tagged-revision-min-instances.md]
source_of_truth: true
canonical_scope: 2026-09-02に完了したCloud Runのmin instance重複設定とタグ付き旧revision整理の確認済み事実、修正、検証、再発防止
sensitivity: internal
---

# Cloud Runのタグ付き旧revisionとmin instance重複設定の整理

## 影響と症状

- 2026-09-02、project `nanami-astro`、region `asia-northeast1` のservice `nanami-products`で、service-level `minScale=1`とrevision-level `minScale=1`が併用されていた。
- タグ付きrevisionは、現行1個と古い7個の合計8個だった。
- 実際の請求影響および鑑定画面性能への直接因果は未確認である。

## 時系列

- 旧状態として、service-level `minScale=1`とrevision-level `minScale=1`の併用、およびタグ付きrevision 8個を確認した。
- 古い7個のタグを削除した。
- revision `nanami-products-00554-lag`を同一コンテナ設定で作成し、revision-level `minScale`を設定しなかった。
- 候補revisionの`/health`が200を返すことを確認した。
- ユーザーの明示承認後、`nanami-products-00554-lag`へ100%のトラフィックを切り替え、タグ`candidate-a314ca69fe`を同revisionへ付け替えた。
- 操作完了時に、service-level `minScale=1`、revision-level `minScale`未設定、100%のトラフィック先が`nanami-products-00554-lag`、タグ数が1、productionの`/health`が200であることを確認した。
- rollback先は`nanami-products-00551-waz`とした。

## 確認済み原因

- 整理前は、service-levelとrevision-levelの両方に`minScale=1`が設定されていた。
- 整理前は、現行1個に加えて古い7個のrevisionにもタグが残っていた。
- 実際の請求影響、鑑定画面性能への直接因果、これらの設定に至った経緯は確認していない。

## 修正と検証

- service-level `minScale=1`を維持し、revision-level `minScale`を設定しないrevision `nanami-products-00554-lag`を作成した。
- 古い7個のタグを削除し、操作完了時のタグ数を1とした。
- 候補revisionおよび100%切り替え後のproductionで、`/health`が200を返すことを確認した。
- 操作完了時の設定とトラフィックを確認した。記録作成時には本番状態を再確認していないため、上記は現在状態を保証するものではない。

## 再発防止

- min instanceはservice-levelだけで管理し、revision-levelには設定しない。
- 不要になったrevisionタグを削除する。
- 候補デプロイ後のtag cleanupと、service-levelとrevision-levelの重複設定を防ぐguard追加は将来課題とする。
- 本番操作は[本番安全の正本](../../docs/PRODUCTION_SAFETY.md)と[リポジトリ規則](../../AGENTS.md)に従う。

## 未確認事項

- 実際の請求影響。
- 旧revisionごとの個別設定。
- 重複設定とタグ残存に至った経緯。
- 鑑定画面性能への直接因果。
- 操作完了後の現在の本番状態。
