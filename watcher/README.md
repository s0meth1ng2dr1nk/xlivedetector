# X アカウント監視ウォッチャー (`watcher/`)

指定した X (Twitter) アカウント（デフォルト: `gkmas_official`, `ikizulive_staff`）の最新投稿をポーリングで確認し、ライブイベントのチケット申込・販売開始と思われる投稿を検知した際に Discord Webhook へ通知するツールです。Python 標準ライブラリのみで動作します。

## 構成

- `watcher/fetch.py`: 投稿の取得（リポスト・返信を除外し、対象アカウント本人の投稿のみを抽出）
- `watcher/filter.py`: キーワードおよび日時表現によるチケット関連投稿の判定
- `watcher/main.py`: 監視のエントリポイント（状態管理・期間フィルタ・Discord 通知）

## 取得方法

認証や有料 API を使わず、以下の 2 段階で取得します。

1. **プライマリ（FxTwitter RSS）**: `https://fxtwitter.com/<screen_name>/feed.xml` を取得し、RSS 2.0 XML をパースします。`dc:creator` / `author` やリンクから本人の投稿のみを残し、リポストや返信は除外します。取得・パースに失敗した場合は約 30 秒間隔で最大 3 回リトライします。
2. **フォールバック（Twitter Syndication）**: FxTwitter RSS が全リトライで失敗した場合、または抽出結果が空（0 件）だった場合のみ、`https://syndication.twitter.com/srv/timeline-profile/screen-name/<screen_name>` を 1 回だけ試行し、埋め込まれた `__NEXT_DATA__` JSON から本人のオリジナル投稿を抽出します。レート制限（HTTP 429）が返った場合はリトライせず即座にエラーとします。

複数アカウントを監視する場合は、取得先への負荷配慮のためアカウント間に 60 秒以上の待機を入れます。

## 状態管理と通知条件

- 既読管理ファイル: `state/seen.json`（アカウントごとに最新 200 件の投稿 ID を保持）
- **初回実行**: `state/seen.json` が存在しない場合は初回実行とみなし、現在取得できた投稿 ID を記録するだけで通知は行いません（初回通知フラッド防止）。
- **通知対象**: 未通知（`seen.json` に未登録）かつ投稿日時が現在から `WATCH_WINDOW_HOURS`（デフォルト 48 時間）以内であり、`watcher/filter.py` の判定で対象となった投稿。1 日 1 回の実行を前提とし、一時的な取得失敗で 1 日分を取りこぼしても 48 時間ウィンドウで拾える設計です（既読 ID 管理により重複通知は防ぎます）。
- 通知対象外・期間外の投稿 ID は即座に `state/seen.json` へ保存されます。通知対象の投稿 ID は Discord 通知が成功した場合のみ既読として保存され、送信失敗時は次回実行時にウィンドウ内であれば再試行されます。
- 一部のアカウントの取得に失敗してもエラーを標準エラー出力に出して残りのアカウント処理を続行し、全アカウントが失敗した場合のみ非 0 で終了します。

## 環境変数 / Secrets

| 変数名 | 必須 | デフォルト | 説明 |
| --- | --- | --- | --- |
| `DISCORD_WEBHOOK_URL` | **必須** | なし | 通知先の Discord Webhook URL（GitHub Actions の Secrets 等に設定）。未設定時は非 0 で終了します。 |
| `WATCH_ACCOUNTS` | 任意 | `gkmas_official,ikizulive_staff` | 監視対象の X アカウント名（カンマ区切り） |
| `WATCH_WINDOW_HOURS` | 任意 | `48` | 通知対象とする投稿の経過時間上限（時間） |

## 動作確認コマンド

```bash
# 構文チェック
python3 -m py_compile watcher/*.py

# フィルタのセルフテスト
python3 watcher/filter.py

# 投稿取得テスト（デフォルト: gkmas_official）
python3 watcher/fetch.py [screen_name]

# ウォッチャー本体の実行
DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..." python3 watcher/main.py
```

## 既知の制限事項

- **ポーリング遅延**: 定期実行（例: 1 日 1 回 09:00 UTC / 18:00 JST）のため、投稿から通知まで最大でポーリング間隔分の遅延が発生します。
- **非公式エンドポイントへの依存**: FxTwitter RSS や Twitter Syndication エンドポイントは非公式のため、仕様変更・一時的な 404/500 エラー・厳しいレート制限（429）により取得できなくなる可能性があります。
- **キーワード判定の精度**: ルールベースのキーワード・日時判定のため、チケット以外の販売告知等による誤検知や、想定外の表現による検知漏れが発生する場合があります。
