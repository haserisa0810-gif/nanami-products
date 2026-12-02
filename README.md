# nanami-products

MCP server for pre-computed astrology chart data (Western / Jyotish / Four Pillars) powered by Swiss Ephemeris.

- **Registered on the [Official MCP Registry](https://registry.modelcontextprotocol.io/)**
- **Usage Guide**: [guide.nanami-astro.com](https://guide.nanami-astro.com/index.html)
- Calculation is code, interpretation is AI.

---


nanami-astro の計算エンジンを利用した、占星術・四柱推命データ生成サービスです。

基本の流れは「販売サイトで購入 → 売上メール取込 → 注文・商品・数量の照合 → 計算・保存 → 購入者へ配布」です。
**設計と運用方針の入口は [基本設計・運用仕様](docs/BASIC_DESIGN.md)** です。
販売先の現行／保留の区分、受信トレイとアーカイブの扱い、既知の差分、本番反映状況をここで確認してください。
実装ファイルの所在は [現在構成の索引](docs/CURRENT_ARCHITECTURE.md)、本番操作は
[デプロイ手順](README_DEPLOY.md) を参照します。

## API連携デモアプリ

`/api-sandbox` では、western / shichusuimei / transit / combined のレスポンスを
JSON・YAML・AI貼り付け用プロンプトで確認できます。

- 無料サンプル: APIキー不要。固定レスポンスで表示と連携方法を確認します。
- APIキー版: 入力した出生情報から実際に計算します。`X-API-Key` は送信時だけ使用し、ブラウザには保存しません。

### ローカル起動

Python 3.10 以降を使用してください。

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn routes:app --reload
```

起動後、`http://127.0.0.1:8000/api-sandbox` を開きます。無料サンプルは追加設定なしで利用できます。

### 環境変数

APIキーは画面で都度入力し、環境変数やソースコードには保存しません。本番計算APIをローカルで動かす場合は、
既存サービスと同じデータベース接続設定が必要です。デプロイ設定の詳細は `README_DEPLOY.md` を参照してください。

### 使い方

1. 無料サンプルまたはAPIキー版を選びます。
2. API種別と出生情報を入力し、「占術データを作成する」を押します。
3. JSON・YAMLを確認するか、「AIに貼るプロンプト」をコピーしてChatGPT / Claudeへ貼り付けます。

API仕様は `/manual/api`、APIキー発行画面は `/api-key/start` で確認できます。

## License

This project is licensed under AGPL-3.0.
This project uses [nanami-astro](https://github.com/haserisa0810-gif/nanami-astro) 
as its calculation engine, which uses Swiss Ephemeris (pyswisseph).
