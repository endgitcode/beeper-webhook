"""Stateful watcher with initial seeding, batching wait, and cooldown."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any

from .beeper import BeeperReadOnlyClient, Message
from .config import Config, atomic_write_json, default_state_dir
from .filter import clip_excerpt, should_notify
from .webhook import send_webhook


def _msg_key(msg: Message) -> str:
    return f"{msg.chat_id}:{msg.id}"


def _load_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {"seeded": False, "seen": {}, "pending": [], "last_sent_at": 0.0}
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    raw.setdefault("seeded", False)
    raw.setdefault("seen", {})
    raw.setdefault("pending", [])
    raw.setdefault("last_sent_at", 0.0)
    return raw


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
    """Poll Beeper once, update pending queue, and flush webhook if ready."""
    ts = time.time() if now is None else now
    sdir = state_dir or default_state_dir()
    state_file = sdir / "state.json"
    state = _load_state(state_file)
    state["seen"] = _prune_seen(state["seen"], ts)

    beeper = client or BeeperReadOnlyClient(cfg.beeper_base_url, cfg.resolve_beeper_token())
    messages = beeper.fetch_recent_messages()

    if not state["seeded"]:
        for msg in messages:
            state["seen"][_msg_key(msg)] = ts
        state["seeded"] = True
        if not dry_run:
            atomic_write_json(state_file, state, mode=0o600)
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
            state["pending"].append(item)
            added += 1

    pending: list[dict[str, Any]] = state["pending"]
    if not pending:
        if not dry_run:
            atomic_write_json(state_file, state, mode=0o600)
        return "idle"

    oldest_queued = min(float(item.get("queued_at", ts)) for item in pending)
    if ts - oldest_queued < cfg.batch_wait_seconds:
        if not dry_run:
            atomic_write_json(state_file, state, mode=0o600)
        return f"batching ({len(pending)} queued, +{added} new)"

    if ts - float(state.get("last_sent_at", 0.0)) < cfg.cooldown_seconds:
        if not dry_run:
            atomic_write_json(state_file, state, mode=0o600)
        return f"cooldown ({len(pending)} queued)"

    payload = build_payload(cfg, pending)
    if dry_run:
        return f"dry-run would send {len(pending)} messages (networks={payload['networks']})"

    url = cfg.resolve_webhook_url()
    secret = cfg.resolve_webhook_secret()
    status, did = send_webhook(
        url=url,
        event_type=cfg.event_type,
        data=payload,
        webhook_format=cfg.webhook_format,
        secret=secret,
    )
    if not (200 <= status < 300):
        # Keep pending items for retry on next poll
        atomic_write_json(state_file, state, mode=0o600)
        raise RuntimeError(f"webhook failed: HTTP {status} (delivery_id={did})")

    sent_count = len(pending)
    state["pending"] = []
    state["last_sent_at"] = ts
    atomic_write_json(state_file, state, mode=0o600)
    return f"sent {sent_count} messages: HTTP {status} (delivery_id={did})"
