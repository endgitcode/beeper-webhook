"""Offline unit and integration tests for beeper-webhook using fake data and local mock servers."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from beeper_webhook.beeper import BeeperReadOnlyClient, Message
from beeper_webhook.cli import main as cli_main
from beeper_webhook.config import Config, read_private_file, save_config
from beeper_webhook.filter import should_notify
from beeper_webhook.watcher import build_payload, poll_once
from beeper_webhook.webhook import sign_openbot_body


class FakeBeeperClient(BeeperReadOnlyClient):
    def __init__(self, messages: list[Message]) -> None:
        self._messages = list(messages)

    def fetch_recent_messages(self, *, chat_limit: int = 20, per_chat_limit: int = 10) -> list[Message]:
        return list(self._messages)


class MockWebhookServer:
    def __init__(self, status_code: int = 202) -> None:
        self.status_code = status_code
        self.received: list[dict] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                parent.received.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                        "json": json.loads(body.decode("utf-8")),
                    }
                )
                self.send_response(parent.status_code)
                self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/v1/webhooks/fake"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class TestBeeperWebhook(unittest.TestCase):
    def test_filter_modes_and_overrides(self) -> None:
        cfg = Config(
            default_mode="important",
            networks={"Discord": "all", "Slack": "off"},
            chats={"chat-muted": "off", "chat-vip": "all"},
            keywords=["deadline", "至急"],
        )
        # Own messages are always ignored
        self.assertFalse(should_notify(cfg, network="Discord", chat_id="c1", text="urgent", is_sender=True))
        # Network = all
        self.assertTrue(should_notify(cfg, network="Discord", chat_id="c1", text="hello there", is_sender=False))
        # Chat override -> off
        self.assertFalse(should_notify(cfg, network="Discord", chat_id="chat-muted", text="urgent", is_sender=False))
        # Network = off
        self.assertFalse(should_notify(cfg, network="Slack", chat_id="c2", text="deadline", is_sender=False))
        # Chat override -> all even when network is off
        self.assertTrue(should_notify(cfg, network="Slack", chat_id="chat-vip", text="hey", is_sender=False))
        # Default mode = important
        self.assertFalse(should_notify(cfg, network="LINE", chat_id="c3", text="good morning", is_sender=False))
        self.assertTrue(should_notify(cfg, network="LINE", chat_id="c3", text="至急確認してください", is_sender=False))

    def test_openbot_hmac_signature(self) -> None:
        sig = sign_openbot_body("test-secret", "1700000000", "deliv-1", b'{"type":"test","data":{"ok":true}}')
        self.assertEqual(
            sig,
            "sha256=47603d31a339749ea6b2cab575514a71db2b9a1fe7eb65a986bc767db85de3fe",
        )

    def test_signal_only_hides_message_text(self) -> None:
        cfg = Config(signal_only=True)
        payload = build_payload(
            cfg,
            [
                {
                    "chat_id": "c1",
                    "network": "Discord",
                    "chat_title": "Project",
                    "sender": "Alice",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "text": "secret body text",
                }
            ],
        )
        self.assertEqual(payload, {"source": "beeper", "changed": True, "networks": ["Discord"], "count": 1})
        self.assertNotIn("secret body text", json.dumps(payload))

    def test_private_file_rejects_loose_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "secret"
            p.write_text("topsecret\n", encoding="utf-8")
            os.chmod(p, 0o644)
            with self.assertRaises(PermissionError):
                read_private_file(p, "Secret")
            os.chmod(p, 0o600)
            self.assertEqual(read_private_file(p, "Secret"), "topsecret")

    def test_end_to_end_seed_batch_send_and_signature(self) -> None:
        server = MockWebhookServer(status_code=202)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cdir = Path(tmp) / "cfg"
                sdir = Path(tmp) / "state"
                cdir.mkdir(mode=0o700)
                url_file = cdir / "webhook.url"
                sec_file = cdir / "webhook.secret"
                url_file.write_text(server.url + "\n", encoding="utf-8")
                sec_file.write_text("demo-secret-123\n", encoding="utf-8")
                os.chmod(url_file, 0o600)
                os.chmod(sec_file, 0o600)

                cfg = Config(
                    webhook_url_file=str(url_file),
                    webhook_secret_file=str(sec_file),
                    webhook_format="openbot",
                    networks={"Discord": "all"},
                    batch_wait_seconds=10,
                    cooldown_seconds=30,
                )

                old_msg = Message("m1", "c1", "Discord", "General", "Bob", False, "2026-01-01T00:00:00Z", "old msg")
                client = FakeBeeperClient([old_msg])

                # 1. First run seeds without sending
                r1 = poll_once(cfg, client=client, state_dir=sdir, now=1000.0)
                self.assertIn("seeded 1", r1)
                self.assertEqual(len(server.received), 0)

                # 2. New message enters batching wait
                new_msg = Message("m2", "c1", "Discord", "General", "Alice", False, "2026-01-01T00:01:00Z", "hello!")
                client = FakeBeeperClient([old_msg, new_msg])
                r2 = poll_once(cfg, client=client, state_dir=sdir, now=1005.0)
                self.assertIn("batching", r2)
                self.assertEqual(len(server.received), 0)

                # 3. After batch_wait_seconds, sends signed OpenBot webhook
                r3 = poll_once(cfg, client=client, state_dir=sdir, now=1020.0)
                self.assertIn("sent 1 messages: HTTP 202", r3)
                self.assertEqual(len(server.received), 1)

                req = server.received[0]
                ts = req["headers"]["x-openbot-timestamp"]
                did = req["headers"]["x-openbot-delivery-id"]
                sig = req["headers"]["x-openbot-signature"]
                self.assertEqual(sig, sign_openbot_body("demo-secret-123", ts, did, req["body"]))
                self.assertEqual(req["json"]["type"], "beeper")
                self.assertEqual(req["json"]["data"]["count"], 1)

                # 4. Subsequent poll is idle (no duplicates)
                r4 = poll_once(cfg, client=client, state_dir=sdir, now=1060.0)
                self.assertEqual(r4, "idle")
                self.assertEqual(len(server.received), 1)
        finally:
            server.close()

    def test_cli_roundtrip(self) -> None:
        server = MockWebhookServer(status_code=200)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cdir = Path(tmp) / "cfg"
                self.assertEqual(cli_main(["--config-dir", str(cdir), "init", "--format", "openbot"]), 0)
                self.assertEqual(cli_main(["--config-dir", str(cdir), "network", "set", "Discord", "all"]), 0)
                self.assertEqual(cli_main(["--config-dir", str(cdir), "word", "add", "deploy"]), 0)
                self.assertEqual(cli_main(["--config-dir", str(cdir), "status"]), 0)

                (cdir / "webhook.url").write_text(server.url + "\n", encoding="utf-8")
                (cdir / "webhook.secret").write_text("cli-secret\n", encoding="utf-8")
                os.chmod(cdir / "webhook.url", 0o600)
                os.chmod(cdir / "webhook.secret", 0o600)

                self.assertEqual(cli_main(["--config-dir", str(cdir), "test"]), 0)
                self.assertEqual(len(server.received), 1)
                self.assertEqual(server.received[0]["json"]["type"], "test")
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
