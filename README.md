# DORA の指標を GitHub Actions で集める（導入キット）

版 1.0（2026-12-14）　提供元: 福原玄　リポジトリ: https://github.com/leadlea/dora-metrics

GitHub の記録から、DORA の4指標と PR の回数を毎週集計する仕組みです。リポジトリにファイルを置き、変数を1つか2つ登録すると、毎週月曜の朝に Actions の画面へ表が出ます。

- 集計は読み取りだけです。デプロイや本番の環境には触れません。
- 外部のサービスや、追加のライブラリは使いません。GitHub の REST API と、Python の標準ライブラリだけで動きます。
- 期間を2つ以上並べられるので、開発の進め方を変える前と後を比べられます。

導入手順の全体は `runbook.html` にあります。取得してから、ブラウザで開いてください。各ファイルとコマンドに「コピー」ボタンが付いています。

解説記事（Qiita）: [DORA の4指標を GitHub Actions だけで毎週集める](https://qiita.com/mjof8673/items/d16a8281ce63baba11a4)

## 中身

| パス | 役割 |
|---|---|
| `runbook.html` | 導入の手順書（指標の定義、導入の8手順、読み方、限界、うまく動かないとき） |
| `template/.github/workflows/dora.yml` | 毎週月曜 9:17（日本時間）と手動で、テストと集計を流すワークフロー |
| `template/.github/dora/dora_metrics.py` | 集計のスクリプト。依存なし、Python 3.9 以上 |
| `template/.github/dora/test_dora_metrics.py` | 集計の単体テスト。合成データだけを使う |
| `template/.github/pull_request_template.md` | PR の種別（取り消し・ホットフィックス）と、戻す手順を書く欄 |
| `template/docs/dora-metrics.md` | チーム向けの、測り方と読み方の説明 |
| `template/.kiro/steering/dora-metrics.md` | 記録の残し方のルール。Kiro のエージェントも従う |
| `tools/` | `runbook.html` を作り直す道具（このリポジトリの保守用） |

`template/` の中身が、導入先のリポジトリに置くファイルです。このリポジトリでは動きません。

## 測る指標

| 指標 | GitHub での近似 |
|---|---|
| デプロイ頻度 | デプロイのワークフローが成功した回数 |
| 変更のリードタイム | デプロイ対象のコミットの時刻から、その後で最初に成功したデプロイが終わるまで |
| 変更失敗率 | 取り消し・ホットフィックスの PR のマージ数 ÷ 成功したデプロイの回数 |
| 失敗したデプロイからの復旧時間 | 取り消し・ホットフィックスの PR を作ってから、マージ後の最初の成功デプロイが終わるまで |
| PR と Issue（補助） | PR の作成数、マージ数、マージまでの時間、最初のレビューまでの時間、直接コミットの割合、Issue の起票数と完了数 |

## 導入（要約）

前提として、デプロイを GitHub Actions のワークフローで行っていることが必要です。導入先のリポジトリのルートで、次の順に実行します。

```sh
# 1. 作業ブランチを作る
git switch -c feat/dora-metrics

# 2. template/ の中身を写す（同じ名前のファイルが既にあれば上書きしない。そのときの終了コードは 1 になる）
git clone --depth 1 https://github.com/leadlea/dora-metrics.git /tmp/dora-metrics
cp -Rn /tmp/dora-metrics/template/. .
git status --short

# 3. 単体テストを流す（最後に OK と出る）
python3 .github/dora/test_dora_metrics.py

# 4. デプロイのワークフローが deploy.yml 以外なら、ファイル名を変数に登録する
gh variable set DORA_DEPLOY_WORKFLOW --body "release.yml"
```

5. PR を作って、既定ブランチにマージします。
6. Actions の画面で `dora` を開き、Run workflow で手動で実行します。
7. 実行の Summary に表が出ることを確かめます。

変数の一覧、手元での試し方、前後の比べ方は `runbook.html` を見てください。

## 止め方と戻し方

- 一時的に止める: `gh workflow disable dora.yml` を実行する。
- すべてを外す: 導入の PR を Revert し、登録した変数を消す。

集計は読み取りだけなので、止めても、リポジトリのデータは変わりません。

## 分かっていることと、まだ分からないこと

- 4指標は、どれも GitHub の記録から作った近似です。DORA の定義どおりの値ではありません。
- 変更失敗率と復旧時間は、PR のタイトルとラベルの目印（`revert`・`hotfix`）だけから数えます。目印の無い失敗は数えられません。
- タグや release で動くデプロイは、いまの作りでは数えられません。
- 単体テストは、Python 3.9.6（手元）と 3.12（CI）で通ることを確かめています。

## 出典とライセンス

- DORA, "DORA's software delivery performance metrics." https://dora.dev/guides/dora-metrics-four-keys/
- DORA, "A history of DORA's software delivery metrics." https://dora.dev/insights/dora-metrics-history/
- 指標の定義は、上の資料を日本語で要約したものです。訳は作成者によります。
- このキットは MIT License で公開しています（`LICENSE` を参照）。
