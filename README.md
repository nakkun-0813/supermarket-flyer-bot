# 🛒 AI Supermarket Flyer Notifier (Supermarket Flyer Bot)

好きなスーパーのWebチラシURLを対話形式で登録するだけで、毎朝AI（Gemini Vision）がチラシを読み取り、**「本日有効な特売商品」**だけを抽出して **LINE / Discord / Slack** へ自動通知するサーバーレス・ボットです。

## ✨ 主な特徴

- **AIによるチラシ位置の自動キャリブレーション (`setup_store.py`)**
  - URLを入力すると、Geminiがスクリーンショットから「一覧→詳細の初期クリック位置」「チラシ紙面の切り抜き座標」「次ページへめくるボタン位置」を自動推論します。
  - 赤枠付きのプレビュー画像を確認しながら、対話形式で微調整・リセット・既存店舗の上書き/削除を行い、`stores.json` に保存できます。
  - 別タブで開くチラシや複数ページ（最大4ページ自動検出）にも対応します。
- **日付枠の厳密判定（過去日・未来日の誤抽出を防止）**
  - チラシ内の日付ボックス構造を認識し、さらにPython側（`date_utils.py`）で年またぎ（`12/28〜1/3`）、月またぎ省略（`12/29〜3`）、漢字表記（`12月25日`）、列挙表記（`12/24・26`）、終了日表記（`〜12/26まで`）を厳密判定します。
- **マルチアウトプット対応 (`notifier.py`)**
  - GitHub Secrets に設定した通知先（**LINE Messaging API / Discord Webhook / Slack Webhook**）を自動検知し、段落・改行単位で文字数制限に合わせて安全に分割配信します。
- **完全サーバーレス運用**
  - GitHub Actions（`pip` / Playwright ブラウザキャッシュ付き）で毎日自動実行でき、設定不足や配信失敗時は非ゼロ終了コードで検知できます。

---

## 🚀 セットアップ手順

### 1. リポジトリのフォーク＆クローン
このリポジトリをフォークし、手元のPCにクローンします。

```bash
git clone https://github.com/<your-username>/supermarket-flyer-bot.git
cd supermarket-flyer-bot
pip install -r requirements.txt
playwright install chromium
```

### 2. 対話スクリプトでスーパーのチラシを登録 (`setup_store.py`)
環境変数に `GEMINI_API_KEY` をセットして、`setup_store.py` を実行します。

```bash
export GEMINI_API_KEY="AIzaSy..."
python setup_store.py
```

1. 店舗名とチラシページのURLを入力します（既存店舗がある場合は新規登録・再設定・削除を選べます）。
2. `setup_previews/` フォルダに、AIが認識した領域（赤枠）と切り抜きプレビュー画像が出力されます。
3. 画像を確認し、問題なければ `y` を入力すると `stores.json` に保存されます。ズレている場合は修正指示を送るか、`reset` で初期画面からやり直せます。
4. 登録が終わったら `stores.json` を GitHub にコミット＆プッシュします。

> **ヒント**: 設定ファイルパスを変えたい場合は環境変数 `STORES_CONFIG_PATH` を指定できます（`setup_store.py` / `run_pipeline.py` 両対応）。

#### `stores.json` の設定例

```json
{
  "stores": [
    {
      "id": "store_1",
      "name": "サンプルスーパー駅前店",
      "url": "https://example.com/flyer",
      "viewport": { "width": 1440, "height": 1400 },
      "initial_click": { "x": 320, "y": 480 },
      "clip_area": { "x": 120, "y": 150, "width": 1200, "height": 1100 },
      "is_double_spread": true,
      "next_page_click": { "x": 1350, "y": 700 },
      "max_pages": 2
    }
  ]
}
```

※ 座標ズレしやすいサイトでは、任意で `initial_click_selector` / `clip_selector` / `next_page_selector` / `dismiss_selectors`（CSSセレクタ）を併用することも可能です。

### 3. 抽出商品の好みを調整 (`preferences.py`)
`preferences.py` を編集することで、優先して抽出するカテゴリ（生鮮・卵・牛乳など）や除外カテゴリ（お酒・衣料品など）、1店舗あたりの最大品数を自由に変更できます。

### 4. ローカルでの動作確認（ドライラン）
通知を飛ばさずにキャプチャとAI抽出だけを試したい場合は `--dry-run` を使えます。

```bash
python run_pipeline.py --dry-run
```

### 5. GitHub Secrets の設定
GitHub リポジトリの **Settings > Secrets and variables > Actions** から、以下のシークレットを登録します。

| Secret名 | 必須 | 説明 |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | **必須** | Google AI Studio で発行した Gemini API キー |
| `LINE_CHANNEL_ACCESS_TOKEN` | 任意 | LINE Messaging API のチャネルアクセストークン |
| `DISCORD_WEBHOOK_URL` | 任意 | Discord チャンネルの Incoming Webhook URL |
| `SLACK_WEBHOOK_URL` | 任意 | Slack チャンネルの Incoming Webhook URL |

※通知先（LINE / Discord / Slack）は、少なくとも1つ設定されていれば動作します（複数設定するとすべてに同時配信されます）。

### 6. GitHub Actions での動作確認
GitHub の **Actions** タブから **Daily Supermarket Flyer Bot** を選択し、**Run workflow** をクリックして通知が届けば完了です（`dry_run` にチェックを入れると通知なしのテスト実行もできます）。

---

## 🧪 テストの実行

```bash
python -m unittest discover -s tests -v
```
