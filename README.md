# beeper-webhook

[日本語READMEはこちら (README.ja.md)](README.ja.md)

**Read-only Beeper Desktop API watcher that filters incoming messages across LINE, Discord, Slack, WhatsApp, Instagram, etc. and pushes signed webhooks to OpenBot or any generic endpoint.**

> **Disclaimer:** This is an unofficial community tool and is not affiliated with, endorsed by, or sponsored by Beeper or OpenBot.

## Why `beeper-webhook`?

- **Strictly read-only by design:** Uses only `GET` endpoints of the local [Beeper Desktop API](https://developers.beeper.com/desktop-api). No message sending, marking read, or deleting code exists in this repository.
- **Event-driven (zero idle AI cost):** Your AI agent wakes up only when a matching message arrives—no 5-minute LLM polling.
- **Flexible filtering:** Configure `all`, `important` (keyword match), or `off` per network (`Discord`, `LINE`, `Slack`, etc.) or per chat ID, with batching and cooldown.
- **OpenBot & generic webhooks:** Built-in HMAC-SHA256 signing compatible with OpenBot webhook routines (`x-openbot-timestamp`, `x-openbot-delivery-id`, `x-openbot-signature`) as well as generic JSON webhooks (n8n, custom servers).
- **Privacy mode (`--signal-only`):** Optionally send only a change signal (`{"changed": true, "networks": [...]}`) with zero message text.
- **Zero external dependencies:** Pure Python 3.11+ standard library.

## Quick Start

### 1. Install

```bash
pip install .
# or editable install for development:
pip install -e .
```

### 2. Enable Beeper Desktop API

In Beeper Desktop, go to **Settings → Developers**, enable the local Desktop API, and create a read token.

### 3. Initialize & Store Secrets (`0600`)

```bash
beeper-webhook init --format openbot
# Use --signal-only if you never want message excerpts in webhook payloads
```

Save your credentials with `0600` permissions (never commit them to Git):

```bash
umask 077
read -rs -p "Beeper Token: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/beeper.token && unset v && echo
read -rs -p "Webhook URL: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/webhook.url && unset v && echo
read -rs -p "Webhook Secret: " v && printf '%s\n' "$v" > ~/.config/beeper-webhook/webhook.secret && unset v && echo
```

*(You can also pass `BEEPER_API_TOKEN`, `BEEPER_WEBHOOK_URL`, and `BEEPER_WEBHOOK_SECRET` via environment variables.)*

### 4. Test & Configure Rules

```bash
# Send a signed connectivity test
beeper-webhook test

# Manage per-network rules
beeper-webhook network set Discord all
beeper-webhook network set LINE important
beeper-webhook network set Slack off
beeper-webhook network list

# Manage keywords (used when mode is "important")
beeper-webhook word add "urgent"
beeper-webhook word remove "cancelled"
beeper-webhook word list

# Inspect current configuration (never prints secrets)
beeper-webhook status
```

### 5. Run the Watcher

The first run automatically seeds existing messages without sending alerts.

```bash
# Single poll (great for cron or systemd timers)
beeper-webhook watch --once

# Continuous polling
beeper-webhook watch --interval 30
```

See [examples/beeper-webhook.service](examples/beeper-webhook.service) and [examples/beeper-webhook.timer](examples/beeper-webhook.timer) for a ready-to-use `systemd --user` timer.

## Security Model

- Secret files (`beeper.token`, `webhook.url`, `webhook.secret`) are rejected if readable by group/others (`chmod 600` enforced).
- Secrets and webhook URLs are never printed to stdout or stderr.
- State files (`~/.local/state/beeper-webhook/state.json`) are written atomically with mode `0600`.
- With `--signal-only`, the state file never holds message text, senders, or chat titles: queued messages are kept only as their network and the time they were queued. Content queued before signal-only was switched on is dropped on the next poll.

## Retries & Duplicate Handling (for receivers)

Delivery is **at-least-once**. A notification can arrive more than once, so receivers should deduplicate:

- **Deduplicate on the delivery ID** (`x-openbot-delivery-id`, or `x-webhook-delivery-id` for the generic format). When a send fails (HTTP error, timeout, connection refused) or the watcher stops mid-send, the next poll resends the **same notification with the same delivery ID and the same body**. Remember processed IDs for at least as long as the watcher may keep retrying (a day is a safe default) and acknowledge a repeated ID with `2xx` without acting on it again.
- **Do not deduplicate on the signature or timestamp.** Every attempt carries a fresh timestamp (`x-openbot-timestamp` / `x-webhook-timestamp`) and therefore a different signature, so freshness checks keep working.
- **New messages never join a pending notification.** Messages that arrive while a notification is being retried wait and are sent later as a separate notification with a new delivery ID.
- A `2xx` response marks a notification as delivered. If the receiver processes a request but the response is lost, the same notification is sent again, which the delivery-ID check absorbs.

## Development & Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
