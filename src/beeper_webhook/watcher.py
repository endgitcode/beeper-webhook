"""Stateful watcher with initial seeding, batching wait, and cooldown.

Delivery is at-least-once. When a batch is ready it becomes the *outbox*: one
notification with a delivery ID fixed at that moment. The outbox is written to
the state file before the request is sent, so a failed request, a crash, or a
restart resends exactly the same notification (same delivery ID, same data)
on the next poll. Messages that arrive in the meantime wait in ``pending`` and
go out later as a notification of their own, with a new delivery ID.

In signal-only mode no message text, sender, or chat title is kept in the
state file: pending entries hold only the network and when they were queued.
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any
import uuid

from .beeper import BeeperReadOnlyClient, Message
from .config import Config, atomic_write_json, default_state_dir
from .filter import clip_excerpt, should_notify
from .webhook import send_webhook


def _msg_key(msg: Message) -> str:
    return f"{msg.chat_id}:{msg.id}"


def _load_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {"seeded": False, "seen": {}, "pending": [], "last_sent_at": 0.0, "outbox": None}
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    raw.setdefault("seeded", False)
    raw.setdefault("seen", {})
    raw.setdefault("pending", [])
    raw.setdefault("last_sent_at", 0.0)
    raw.setdefault("outbox", None)
    return raw


def _signal_item(item: dict[str, Any]) -> dict[str, Any]:
    """What signal-only mode keeps of a queued message: no text, sender, or chat."""
    return {"network": item["network"], "queued_at": item.get("queued_at", 0.0)}


def _signal_data(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": data.get("source", "beeper"),
        "changed": True,
        "networks": list(data.get("networks", [])),
        "count": int(data.get("count", 0)),
    }


def _drop_text(state: dict[str, Any]) -> None:
    """Strip message content queued before signal-only mode was switched on."""
    state["pending"] = [_signal_item(item) for item in state["pending"]]
    outbox = state.get("outbox")
    if outbox and "changed" not in outbox["data"]:
        outbox["data"] = _signal_data(outbox["data"])


def _new_delivery_id(ts: float) -> str:
    return f"beeper-{int(ts)}-{uuid.uuid4().hex[:12]}"


def _prune_seen(seen: dict[str, float], now: float, ttl: float = 7 * 86400) -> dict[str, float]:
    return {k: t for k, t in seen.items() if now - float(t) <= ttl}


def build_payload(cfg: Config, pending: list[dict[str, Any]]) -> dict[str, Any]:
    """Build webhook data payload, respecting signal_only privacy mode."""
    networks = sorted({item["network"] for item in pending})
    if cfg.signal_only:
        return {
            "source": "beeper",
            "changed": True,
            "networks": networks,
            "count": len(pending),
        }

    by_chat: dict[str, dict[str, Any]] = {}
    for item in pending:
        cid = item["chat_id"]
        group = by_chat.setdefault(
            cid,
            {
                "network": item["network"],
                "chat_title": item["chat_title"],
                "messages": [],
            },
        )
        group["messages"].append(
            {
                "sender": item["sender"],
                "timestamp": item["timestamp"],
                "excerpt": clip_excerpt(item["text"], cfg.max_excerpt_chars),
            }
        )

    chats = list(by_chat.values())[: cfg.max_chats_per_batch]
    return {
        "source": "beeper",
        "networks": networks,
        "count": len(pending),
        "chats": chats,
    }


def poll_once(
    cfg: Config,
    *,
    client: BeeperReadOnlyClient | None = None,
    state_dir: Path | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> str:
    """Poll Beeper once, update the pending queue, and send at most one webhook.

    An unsent outbox is resent first, with its delivery ID; otherwise a ready
    batch becomes the outbox and is sent. A failed send keeps the outbox for
    the next poll and raises RuntimeError.
    """
    ts = time.time() if now is None else now
    sdir = state_dir or default_state_dir()
    state_file = sdir / "state.json"
    state = _load_state(state_file)
    state["seen"] = _prune_seen(state["seen"], ts)
    if cfg.signal_only:
        _drop_text(state)

    def save() -> None:
        if not dry_run:
            atomic_write_json(state_file, state, mode=0o600)

    beeper = client or BeeperReadOnlyClient(cfg.beeper_base_url, cfg.resolve_beeper_token())
    messages = beeper.fetch_recent_messages()

    if not state["seeded"]:
        for msg in messages:
            state["seen"][_msg_key(msg)] = ts
        state["seeded"] = True
        save()
        return f"seeded {len(messages)} existing messages (no alerts sent)"

    added = 0
    for msg in messages:
        key = _msg_key(msg)
        if key in state["seen"]:
            continue
        state["seen"][key] = ts
        if should_notify(
            cfg,
            network=msg.network,
            chat_id=msg.chat_id,
            text=msg.text,
            is_sender=msg.is_sender,
        ):
            item = asdict(msg)
            item["queued_at"] = ts
            state["pending"].append(_signal_item(item) if cfg.signal_only else item)
            added += 1

    pending: list[dict[str, Any]] = state["pending"]
    outbox = state["outbox"]
    if outbox:
        if dry_run:
            return (f"dry-run would resend {outbox['count']} messages "
                    f"(delivery_id={outbox['delivery_id']}, {len(pending)} queued)")
        return _send(cfg, state, save, ts, resend=True)

    if not pending:
        save()
        return "idle"

    oldest_queued = min(float(item.get("queued_at", ts)) for item in pending)
    if ts - oldest_queued < cfg.batch_wait_seconds:
        save()
        return f"batching ({len(pending)} queued, +{added} new)"

    if ts - float(state.get("last_sent_at", 0.0)) < cfg.cooldown_seconds:
        save()
        return f"cooldown ({len(pending)} queued)"

    payload = build_payload(cfg, pending)
    if dry_run:
        return f"dry-run would send {len(pending)} messages (networks={payload['networks']})"

    # Fix the notification before sending, so a failure or restart resends the same one.
    state["outbox"] = {
        "delivery_id": _new_delivery_id(ts),
        "data": payload,
        "count": len(pending),
        "created_at": ts,
        "attempts": 0,
    }
    state["pending"] = []
    save()
    return _send(cfg, state, save, ts, resend=False)


def _send(cfg: Config, state: dict[str, Any], save, ts: float, *, resend: bool) -> str:
    """Send the outbox once. Success clears it; failure keeps it and raises."""
    outbox = state["outbox"]
    did = outbox["delivery_id"]
    outbox["attempts"] = int(outbox.get("attempts", 0)) + 1
    try:
        status, did = send_webhook(
            url=cfg.resolve_webhook_url(),
            event_type=cfg.event_type,
            data=outbox["data"],
            webhook_format=cfg.webhook_format,
            secret=cfg.resolve_webhook_secret(),
            delivery_id=did,
        )
    except OSError as exc:  # connection refused, timeout, DNS (never shows the URL)
        save()
        raise RuntimeError(
            f"webhook failed: {type(exc).__name__} (delivery_id={did}, "
            f"attempt {outbox['attempts']}; will resend)") from None
    if not (200 <= status < 300):
        save()
        raise RuntimeError(
            f"webhook failed: HTTP {status} (delivery_id={did}, "
            f"attempt {outbox['attempts']}; will resend)")

    state["outbox"] = None
    state["last_sent_at"] = ts
    save()
    verb = "resent" if resend else "sent"
    return f"{verb} {outbox['count']} messages: HTTP {status} (delivery_id={did})"
