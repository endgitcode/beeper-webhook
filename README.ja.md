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

## ライセンス

[MIT](LICENSE)
