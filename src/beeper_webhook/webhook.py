"""Signed webhook sender supporting OpenBot and generic JSON endpoints."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
import urllib.error
import urllib.request
import uuid


def sign_openbot_body(secret: str, timestamp: str, delivery_id: str, body: bytes) -> str:
    """Compute OpenBot HMAC-SHA256 signature: sha256=HMAC(secret, '<ts>.<id>.<body>')."""
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(f"{timestamp}.{delivery_id}.".encode("utf-8"))
    mac.update(body)
    return "sha256=" + mac.hexdigest()


def send_webhook(
    *,
    url: str,
    event_type: str,
    data: dict[str, Any],
    webhook_format: str = "openbot",
    secret: str | None = None,
    delivery_id: str | None = None,
    timeout: int = 15,
) -> tuple[int, str]:
    """Send a JSON event to the configured webhook endpoint. Never logs URL or secret."""
    ts = str(int(time.time()))
    did = delivery_id or f"beeper-{ts}-{uuid.uuid4().hex[:12]}"
    payload = {"type": event_type, "data": data}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "beeper-webhook/0.1",
    }

    if webhook_format == "openbot":
        if not secret:
            raise ValueError("Webhook signing secret is required for openbot format")
        headers["x-openbot-timestamp"] = ts
        headers["x-openbot-delivery-id"] = did
        headers["x-openbot-signature"] = sign_openbot_body(secret, ts, did, body)
    else:
        headers["x-webhook-timestamp"] = ts
        headers["x-webhook-delivery-id"] = did
        if secret:
            headers["x-webhook-signature"] = sign_openbot_body(secret, ts, did, body)

    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, did
    except urllib.error.HTTPError as exc:
        return exc.code, did
