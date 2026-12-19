"""Offline unit and integration tests for beeper-webhook using fake data and local mock servers."""
from __future__ import annotations

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import socket
import threading
import unittest
from unittest import mock

from beeper_webhook.beeper import BeeperReadOnlyClient, Message
from beeper_webhook.cli import main as cli_main
from beeper_webhook.config import Config, read_private_file, save_config
from beeper_webhook.filter import should_notify
from beeper_webhook import watcher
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


def _free_url() -> str:
    """A local URL where nothing listens (connection refused)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1/webhooks/fake"


def _msg(mid: str, text: str, *, network: str = "Discord", chat: str = "c1") -> Message:
    return Message(mid, chat, network, "Project room", "Alice", False, "2026-01-01T00:00:00Z", text)


class RetryTestBase(unittest.TestCase):
    """A temporary config and state folder; the webhook URL can be pointed anywhere."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cdir = Path(tmp.name) / "cfg"
        cdir.mkdir(mode=0o700)
        self.sdir = Path(tmp.name) / "state"
        self.url_file = cdir / "webhook.url"
        sec_file = cdir / "webhook.secret"
        sec_file.write_text("retry-secret\n", encoding="utf-8")
        os.chmod(sec_file, 0o600)
        self.point_to(_free_url())
        self.cfg = Config(
            webhook_url_file=str(self.url_file),
            webhook_secret_file=str(sec_file),
            webhook_format="openbot",
            default_mode="all",
            batch_wait_seconds=0,
            cooldown_seconds=30,
        )

    def point_to(self, url: str) -> None:
        self.url_file.write_text(url + "\n", encoding="utf-8")
        os.chmod(self.url_file, 0o600)

    def server(self, status: int = 202) -> MockWebhookServer:
        srv = MockWebhookServer(status_code=status)
        self.addCleanup(srv.close)
        self.point_to(srv.url)
        return srv

    def poll(self, messages: list[Message], now: float, cfg: Config | None = None) -> str:
        return poll_once(cfg or self.cfg, client=FakeBeeperClient(messages), state_dir=self.sdir, now=now)

    def state(self) -> dict:
        return json.loads((self.sdir / "state.json").read_text(encoding="utf-8"))

    def state_text(self) -> str:
        return (self.sdir / "state.json").read_text(encoding="utf-8")


class TestResend(RetryTestBase):
    def test_http_failure_resends_the_same_notification_and_new_messages_wait(self) -> None:
        self.poll([], 1000.0)  # seed
        srv = self.server(status=500)
        first = _msg("m1", "first message")
        with self.assertRaises(RuntimeError) as cm:
            self.poll([first], 1010.0)
        self.assertIn("HTTP 500", str(cm.exception))
        self.assertIn("attempt 1; will resend", str(cm.exception))
        did = srv.received[0]["headers"]["x-openbot-delivery-id"]
        self.assertIn(did, str(cm.exception))
        self.assertEqual(self.state()["outbox"]["delivery_id"], did)

        # a new message arrives while the first notification is still failing
        second = _msg("m2", "second message")
        with self.assertRaises(RuntimeError):
            self.poll([first, second], 1020.0)
        srv.status_code = 202
        result = self.poll([first, second], 1030.0)
        self.assertEqual(result, f"resent 1 messages: HTTP 202 (delivery_id={did})")

        ids = [r["headers"]["x-openbot-delivery-id"] for r in srv.received]
        self.assertEqual(ids, [did, did, did])
        bodies = [r["json"] for r in srv.received]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0], bodies[2])  # the new message never joins it
        self.assertEqual(bodies[2]["data"]["count"], 1)
        self.assertNotIn("second message", json.dumps(bodies, ensure_ascii=False))
        for r in srv.received:  # each attempt is signed with its own timestamp
            h = r["headers"]
            self.assertEqual(h["x-openbot-signature"],
                             sign_openbot_body("retry-secret", h["x-openbot-timestamp"], did, r["body"]))

        # the new message is a notification of its own, after the cooldown
        self.assertEqual(self.poll([first, second], 1040.0), "cooldown (1 queued)")
        result = self.poll([first, second], 1061.0)
        self.assertTrue(result.startswith("sent 1 messages: HTTP 202"), result)
        later = srv.received[-1]
        self.assertNotEqual(later["headers"]["x-openbot-delivery-id"], did)
        self.assertIn("second message", json.dumps(later["json"], ensure_ascii=False))
        self.assertNotIn("first message", json.dumps(later["json"], ensure_ascii=False))
        self.assertEqual(self.poll([first, second], 1100.0), "idle")
        self.assertEqual(len(srv.received), 4)

    def test_connection_failure_keeps_the_notification(self) -> None:
        self.poll([], 1000.0)
        msg = _msg("m1", "hello")
        with self.assertRaises(RuntimeError) as cm:  # nothing listens at the URL
            self.poll([msg], 1010.0)
        self.assertIn("URLError", str(cm.exception))
        self.assertNotIn("127.0.0.1", str(cm.exception))  # the URL is never shown
        did = self.state()["outbox"]["delivery_id"]
        self.assertEqual(self.state()["outbox"]["attempts"], 1)
        srv = self.server()
        self.assertEqual(self.poll([msg], 1020.0), f"resent 1 messages: HTTP 202 (delivery_id={did})")
        self.assertEqual(srv.received[0]["headers"]["x-openbot-delivery-id"], did)
        self.assertIsNone(self.state()["outbox"])

    def test_a_restart_during_sending_resends_the_same_notification(self) -> None:
        self.poll([], 1000.0)
        msg = _msg("m1", "hello")
        # the process dies while the request is on its way
        with mock.patch.object(watcher, "send_webhook", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.poll([msg], 1010.0)
        did = self.state()["outbox"]["delivery_id"]
        self.assertEqual(self.state()["pending"], [])
        # a new process (state read back from disk) sends it with the same ID
        srv = self.server()
        self.assertEqual(self.poll([msg], 1015.0), f"resent 1 messages: HTTP 202 (delivery_id={did})")
        self.assertEqual(srv.received[0]["headers"]["x-openbot-delivery-id"], did)
        self.assertEqual(self.poll([msg], 1100.0), "idle")
        self.assertEqual(len(srv.received), 1)

    def test_dry_run_tells_of_the_resend_and_changes_nothing(self) -> None:
        self.poll([], 1000.0)
        with self.assertRaises(RuntimeError):
            self.poll([_msg("m1", "hello")], 1010.0)
        before = self.state_text()
        did = self.state()["outbox"]["delivery_id"]
        result = poll_once(self.cfg, client=FakeBeeperClient([_msg("m1", "hello"), _msg("m2", "x")]),
                           state_dir=self.sdir, dry_run=True, now=1020.0)
        self.assertEqual(result, f"dry-run would resend 1 messages (delivery_id={did}, 1 queued)")
        self.assertEqual(self.state_text(), before)

    def test_normal_mode_resends_the_same_excerpts(self) -> None:
        self.poll([], 1000.0)
        srv = self.server(status=503)
        msg = _msg("m1", "deploy finished")
        with self.assertRaises(RuntimeError):
            self.poll([msg], 1010.0)
        self.assertIn("deploy finished", self.state_text())  # normal mode keeps excerpts to resend
        srv.status_code = 200
        self.poll([msg], 1020.0)
        chats = [r["json"]["data"]["chats"] for r in srv.received]
        self.assertEqual(chats[0], chats[1])
        self.assertEqual(chats[0][0]["messages"][0]["excerpt"], "deploy finished")


class TestSignalOnlyState(RetryTestBase):
    SECRETS = ("secret body text", "Alice", "Project room")

    def assert_no_content(self, text: str) -> None:
        for word in self.SECRETS:
            self.assertNotIn(word, text)

    def test_no_text_while_waiting_failing_or_sending(self) -> None:
        cfg = replace(self.cfg, signal_only=True, batch_wait_seconds=10)
        self.poll([], 1000.0, cfg)
        msg = _msg("m1", "secret body text")
        self.assertIn("batching", self.poll([msg], 1001.0, cfg))
        self.assert_no_content(self.state_text())
        self.assertEqual(self.state()["pending"], [{"network": "Discord", "queued_at": 1001.0}])

        srv = self.server(status=500)
        with self.assertRaises(RuntimeError):
            self.poll([msg], 1020.0, cfg)
        self.assert_no_content(self.state_text())
        srv.status_code = 202
        self.assertTrue(self.poll([msg], 1030.0, cfg).startswith("resent 1 messages"))
        self.assert_no_content(self.state_text())
        for r in srv.received:
            self.assert_no_content(r["body"].decode("utf-8"))
            self.assertEqual(r["json"]["data"],
                             {"source": "beeper", "changed": True, "networks": ["Discord"], "count": 1})

    def test_text_queued_before_signal_only_is_dropped(self) -> None:
        # queued and failed in normal mode: both the pending entry and the outbox hold text
        self.poll([], 1000.0)
        srv = self.server(status=500)
        with self.assertRaises(RuntimeError):
            self.poll([_msg("m1", "secret body text")], 1010.0)
        state = self.state()
        state["pending"].append({"id": "m2", "chat_id": "c1", "network": "LINE",
                                 "chat_title": "Project room", "sender": "Alice", "is_sender": False,
                                 "timestamp": "2026-01-01T00:00:00Z", "text": "secret body text",
                                 "queued_at": 1011.0})
        (self.sdir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.assertIn("secret body text", self.state_text())
        did = state["outbox"]["delivery_id"]

        signal = replace(self.cfg, signal_only=True)
        srv.status_code = 202
        self.assertEqual(self.poll([], 1020.0, signal), f"resent 1 messages: HTTP 202 (delivery_id={did})")
        self.assert_no_content(self.state_text())
        self.assertEqual(self.state()["pending"], [{"network": "LINE", "queued_at": 1011.0}])
        last = srv.received[-1]
        self.assert_no_content(last["body"].decode("utf-8"))
        self.assertEqual(last["json"]["data"]["changed"], True)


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
