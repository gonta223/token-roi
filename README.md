# token-roi

**そのAI自動化、トークン代に見合ってる?**

![demo](demo_out/demo.gif) — 消費トークン（＝円コスト）に対する利益率（ROI）と成果効率を1コマンドで出すCLI。

- 🐍 Python標準ライブラリのみ・依存ゼロ・単一ファイル
- 💰 Claude各モデルの正確な単価内蔵（キャッシュread/write対応）、`pricing.json`で差し替え可
- 📊 JSONL/CSVログを一括集計して「足を引っ張る施策」を炙り出す
- 🤖 `--json`で全コマンド機械可読 → cronやダッシュボードに組み込める

```
$ token-roi batch log.jsonl

施策               コスト   売上     利益     ROI
--------------------------------------------------------
X記事量産cron       ¥1,860       ¥0  ¥-1,860    -100% 🔴
無人スカウトloop    ¥8,000   ¥2,000  ¥-6,000     -75% 🔴
提案書自動生成        ¥775  ¥30,000  ¥29,225  +3,771% 🟢
合計               ¥10,635  ¥32,000  ¥21,365     +201%
```

## インストール

```bash
git clone <this-repo> && cd token-roi
python3 token_roi.py --help          # そのまま使える
# もしくは
pip install .                        # `token-roi` コマンドが入る
```

## 使い方

### 1) cost — トークン量 → 円

```bash
token-roi cost claude-opus-4-8 -i 500000 -o 100000
token-roi cost fable -i 1000000 -o 100000          # モデル名は部分一致OK
token-roi cost sonnet-5 -i 200000 --cache-read 800000 --cache-write 50000
```

### 2) roi — コスト + 売上 → 利益・ROI%・損益分岐

```bash
# トークンから算出
token-roi roi --label 提案書自動生成 --model claude-opus-4-8 \
  -i 500000 -o 100000 --revenue 30000

# コスト直接指定（月額サブスク・外注費など）
token-roi roi --label 無人cronA --cost 2000 --revenue 0
```

```
施策          : 提案書自動生成
コスト        : ¥775   (claude-opus-4-8 のトークン換算)
売上/成果     : ¥30,000
--------------------------------------------
利益          : ¥29,225
ROI           : +3,771.0%
投下回収倍率  : 38.7x  (売上 ÷ コスト)
損益分岐売上  : ¥775  (これを超えれば黒字)
🟢 黒字。コスト1円あたり 37.71円の利益。
```

### 3) yield — トークン → 成果効率

売上が付かない施策（記事本数・処理件数など）は生産性で測る。

```bash
token-roi yield --label X記事量産 --outcome 12 --unit 本 \
  --model claude-sonnet-5 -i 2000000 -o 400000
# → 本1件あたり 200,000 tok / ¥xx、100万tokあたり 5.0本
```

### 4) batch / yield-batch — ログ一括集計

```bash
token-roi batch log.jsonl          # ROI悪い順（赤字が上）
token-roi yield-batch log.jsonl    # 1件あたりtokが重い順（非効率が上）
```

ログはJSONLかCSV。使える列:

| 列 | 意味 |
|---|---|
| `label` | 施策名 |
| `model` / `input` / `output` | トークンからコスト算出 |
| `cache_read` / `cache_write` / `cache_ttl` | キャッシュトークン（ttl: `5m`/`1h`） |
| `cost` | 円で直接指定（`model`より優先） |
| `other` | トークン以外の追加コスト（円） |
| `revenue` | 売上（batch用） |
| `outcome` / `unit` | 成果数と単位（yield-batch用） |

```json
{"label": "提案書自動生成", "model": "claude-opus-4-8", "input": 500000, "output": 100000, "revenue": 30000}
{"label": "無人スカウトloop", "cost": 8000, "revenue": 2000}
```

`#`始まりの行はコメントとして無視。

### 5) models — 単価テーブル

```bash
token-roi models
```

## 単価のカスタマイズ

`pricing.json`を編集（探索順: `--pricing PATH` > `$TOKEN_ROI_PRICING` > スクリプト隣 > 内蔵デフォルト）。

- Claude系は2026-07時点の公式値。**GPT系は未確認の想定値**（⚠️マーク付き）— 実請求と突き合わせて修正すること
- キャッシュ料金は省略時に自動導出: read = 入力×0.1 / write(5分TTL) = ×1.25 / write(1時間TTL) = ×2.0
- 為替は`usd_jpy_default`、実行時は`--jpy 158`で上書き

## グローバルオプション

| フラグ | 効果 |
|---|---|
| `--json` | JSON出力（全コマンド対応） |
| `--jpy <レート>` | USD/JPY為替を上書き |
| `--pricing <path>` | 単価ファイルを指定 |
| `--version` | バージョン表示 |

## テスト

```bash
python3 -m unittest test_token_roi -v
```

## License

MIT
