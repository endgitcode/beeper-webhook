"""Message filtering rules (per-chat, per-network, keyword matching)."""
from __future__ import annotations

import re
import unicodedata

from .config import Config


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def resolve_mode(cfg: Config, network: str, chat_id: str) -> str:
    if chat_id in cfg.chats:
        return cfg.chats[chat_id]
    net_low = network.casefold()
    for name, mode in cfg.networks.items():
        if name.casefold() == net_low:
            return mode
    return cfg.default_mode


def matches_keywords(text: str, keywords: list[str]) -> bool:
    if not text or not keywords:
        return False
    norm = normalize_text(text)
    escaped = [re.escape(normalize_text(w)) for w in keywords if w.strip()]
    if not escaped:
        return False
    pattern = re.compile("|".join(escaped), re.IGNORECASE)
    return bool(pattern.search(norm))


def should_notify(
    cfg: Config,
    *,
    network: str,
    chat_id: str,
    text: str,
    is_sender: bool,
) -> bool:
    """Return True if an incoming message should trigger a webhook alert."""
    if is_sender:
        return False
    mode = resolve_mode(cfg, network, chat_id)
    if mode == "off":
        return False
    if mode == "all":
        return bool(normalize_text(text))
    if mode == "important":
        return matches_keywords(text, cfg.keywords)
    return False


def clip_excerpt(text: str, limit: int) -> str:
    norm = normalize_text(text)
    if len(norm) <= limit:
        return norm
    return norm[: max(1, limit - 1)].rstrip() + "…"
