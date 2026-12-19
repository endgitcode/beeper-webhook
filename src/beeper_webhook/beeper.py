"""Read-only client for the local Beeper Desktop API.

Intentionally implements GET endpoints only (no send, mark-read, or delete).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any
import urllib.parse
import urllib.request


@dataclass(frozen=True)
class Message:
    id: str
    chat_id: str
    network: str
    chat_title: str
    sender: str
    is_sender: bool
    timestamp: str
    text: str


class BeeperReadOnlyClient:
    """Minimal GET-only wrapper around Beeper Desktop API."""

    def __init__(self, base_url: str, token: str, timeout: int = 10) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            if query:
                url = f"{url}?{query}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def list_accounts(self) -> list[dict[str, Any]]:
        data = self._get("/v1/accounts")
        if isinstance(data, list):
            return data
        return list(data.get("items") or data.get("accounts") or [])

    def list_chats(self, limit: int = 25, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        data = self._get("/v1/chats", {"limit": limit, "cursor": cursor})
        items = list(data.get("items") or data.get("chats") or [])
        next_cursor = data.get("olderCursor") or data.get("nextCursor") or data.get("older_cursor")
        return items, next_cursor

    def list_messages(self, chat_id: str, limit: int = 10) -> list[dict[str, Any]]:
        encoded = urllib.parse.quote(chat_id, safe="")
        data = self._get(f"/v1/chats/{encoded}/messages", {"limit": limit})
        return list(data.get("items") or data.get("messages") or [])

    def fetch_recent_messages(self, *, chat_limit: int = 20, per_chat_limit: int = 10) -> list[Message]:
        chats, _ = self.list_chats(limit=chat_limit)
        out: list[Message] = []
        for chat in chats:
            chat_id = str(chat.get("id") or chat.get("chat_id") or "")
            if not chat_id:
                continue
            network = str(chat.get("network") or chat.get("accountNetwork") or "Unknown")
            title = str(chat.get("title") or chat.get("name") or "Untitled")
            for raw in self.list_messages(chat_id, limit=per_chat_limit):
                msg_id = str(raw.get("id") or "")
                if not msg_id:
                    continue
                out.append(
                    Message(
                        id=msg_id,
                        chat_id=chat_id,
                        network=network,
                        chat_title=title,
                        sender=str(raw.get("senderName") or raw.get("sender") or ""),
                        is_sender=bool(raw.get("isSender") or raw.get("mine") or False),
                        timestamp=str(raw.get("timestamp") or raw.get("time") or ""),
                        text=str(raw.get("text") or ""),
                    )
                )
        return out
