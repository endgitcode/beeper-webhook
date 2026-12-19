# beeper-webhook（日本語ガイド）

[English README](README.md)

**Beeper Desktop API（LINE / Discord / Slack / WhatsApp / Instagram 等）の新着メッセージを「読み取り専用」で監視し、ルールでフィルタして OpenBot や任意の Webhook へ署名付きで通知する軽量ツールです。**

> **注意：** 非公式のコミュニティツールです。Beeper および OpenBot とは無関係です。

## 特徴

- **完全読み取り専用（誤爆ゼロ）**：ローカルの Beeper Desktop API の `GET` エンドポイントのみを使用します。送信・既読・削除のコード自体を含みません。
- **イベント駆動（無駄なAI起動ゼロ）**：条件に一致した新着メッセージが来たときだけ Webhook を叩きます。
- **柔軟なフィルタ**：SNSごと（`Discord`, `LINE`, `Slack` 等）またはチャットIDごとに `all`（全件）/ `important`（キーワード一致のみ）/ `off`（無視）を設定でき、連投のまとめ待機・クールダウンにも対応します。
- **OpenBot / 汎用Webhook対応**：OpenBot公式の HMAC-SHA256 署名（`x-openbot-*`）と、n8nや自作サーバー向けの汎用JSON形式の両方に対応します。
- **プライバシーモード（`--signal-only`）**：外部中継に本文を一切出さず、「新着あり」の合図だけ飛ばすこともできます。
- **外部ライブラリ不要**：Python 3.11+ の標準ライブラリのみで動作します。

## 使い方

### 1. インストール

```bash
pip install .
```

### 2. 初期設定とシークレットの保存（権限 `600`）

```bash
beeper-webhook init --format openbot
```

シークレット類はコマンド履歴に残らない形で保存します（Gitには入れないでください）：

```bash
umask 077
read -rs -p "Beeper Token: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/beeper.token && unset v && echo
read -rs -p "Webhook URL: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/webhook.url && unset v && echo
read -rs -p "Webhook Secret: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/webhook.secret && unset v && echo
```

### 3. 疎通テストとルール設定

```bash
# Webhook疎通テスト
beeper-webhook test

# SNSごとのルール設定・削除
beeper-webhook network set Discord all
beeper-webhook network set LINE important
beeper-webhook network remove Slack

# 重要キーワードの追加・削除
beeper-webhook word add "締切"
beeper-webhook word remove "中止"

# 現在の設定を確認（シークレットは表示されません）
beeper-webhook status
```

### 4. 監視の実行

初回実行時は既存のメッセージを既読シードするだけで、過去の大量通知は起きません。

```bash
# 1回だけ実行（systemdタイマー向け）
beeper-webhook watch --once

# 常駐ポーリング（30秒おき）
beeper-webhook watch --interval 30
```

`systemd --user` タイマーの雛形は `examples/` に同梱しています。

## 再送と重複への対策（受信側の方へ）

通知は **少なくとも1回（at-least-once）** 届けます。同じ通知が2回以上届くことがあるので、受信側で重複を除いてください。

- **配信ID（`x-openbot-delivery-id`、汎用形式では `x-webhook-delivery-id`）で重複を判定してください。** 送信に失敗したとき（HTTPエラー、タイムアウト、接続できない）や、送信中に監視が止まったときは、次の実行で **同じ配信ID・同じ本文の同じ通知** を送り直します。処理済みのIDは再送が続く可能性のある間（目安として1日）覚えておき、同じIDが来たら処理をせずに `2xx` を返してください。
- **署名やタイムスタンプでは重複を判定しないでください。** 送り直すたびにタイムスタンプ（`x-openbot-timestamp` / `x-webhook-timestamp`）を新しくするので署名も変わります。そのため、古い要求を拒む鮮度チェックはそのまま使えます。
- **再送中の通知に新着は混ざりません。** 再送している間に届いたメッセージは待機し、あとで新しい配信IDの別の通知として送ります。
- `2xx` を返した通知は届いたものとして扱います。受信側が処理を終えたのに応答が途中で失われた場合は同じ通知がもう一度届きますが、配信IDの確認で除けます。
- `--signal-only` のときは、待機中の状態ファイル（`~/.local/state/beeper-webhook/state.json`）にも本文・送信者・チャット名を残さず、SNS名と待機を始めた時刻だけを保存します。signal-only にする前に待機していた本文は、次の実行で消します。

## ライセンス

[MIT](LICENSE)
