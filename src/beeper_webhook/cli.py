"""Command-line interface for beeper-webhook."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from . import __version__
from .config import (
    VALID_FORMATS,
    VALID_MODES,
    Config,
    default_config_dir,
    default_state_dir,
    load_config,
    save_config,
)
from .webhook import send_webhook
from .watcher import poll_once


def _config_dir(args: argparse.Namespace) -> Path:
    return Path(args.config_dir).expanduser() if args.config_dir else default_config_dir()


def _state_dir(args: argparse.Namespace) -> Path:
    return Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()


def cmd_init(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg_path = cdir / "config.json"
    if cfg_path.exists() and not args.force:
        print(f"Config already exists: {cfg_path} (use --force to overwrite)", file=sys.stderr)
        return 1

    cfg = Config(
        beeper_base_url=args.beeper_url.rstrip("/"),
        beeper_token_file=str(cdir / "beeper.token"),
        webhook_url_file=str(cdir / "webhook.url"),
        webhook_secret_file=str(cdir / "webhook.secret"),
        webhook_format=args.format,
        signal_only=args.signal_only,
    )
    save_config(cfg, cdir)
    print(f"Initialized config: {cfg_path}")
    print("Next steps (save secrets with mode 0600, never commit them):")
    print(f"  1. Save Beeper API token to:    {cfg.beeper_token_file}")
    print(f"  2. Save Webhook URL to:         {cfg.webhook_url_file}")
    print(f"  3. Save Webhook secret to:      {cfg.webhook_secret_file}")
    print("  4. Run: beeper-webhook test")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cfg = load_config(cdir)
    info = {
        "version": __version__,
        "config_dir": str(cdir),
        "beeper_base_url": cfg.beeper_base_url,
        "webhook_format": cfg.webhook_format,
        "signal_only": cfg.signal_only,
        "default_mode": cfg.default_mode,
        "networks": cfg.networks,
        "chats_configured": len(cfg.chats),
        "keywords_count": len(cfg.keywords),
        "secrets_present": {
            "beeper_token": Path(cfg.beeper_token_file).expanduser().exists(),
            "webhook_url": Path(cfg.webhook_url_file).expanduser().exists(),
            "webhook_secret": Path(cfg.webhook_secret_file).expanduser().exists(),
        },
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_network(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cfg = load_config(cdir)
    if args.action == "list":
        print(json.dumps({"default": cfg.default_mode, "networks": cfg.networks}, ensure_ascii=False, indent=2))
        return 0
    if args.action == "set":
        cfg.networks[args.name] = args.mode
        save_config(cfg, cdir)
        print(f"Set network {args.name} -> {args.mode}")
        return 0
    if args.action == "remove":
        if cfg.networks.pop(args.name, None) is None:
            print(f"Network not configured: {args.name}", file=sys.stderr)
            return 1
        save_config(cfg, cdir)
        print(f"Removed network rule: {args.name}")
        return 0
    return 2


def cmd_chat(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cfg = load_config(cdir)
    if args.action == "list":
        print(json.dumps(cfg.chats, ensure_ascii=False, indent=2))
        return 0
    if args.action == "set":
        cfg.chats[args.chat_id] = args.mode
        save_config(cfg, cdir)
        print(f"Set chat rule -> {args.mode}")
        return 0
    if args.action == "remove":
        if cfg.chats.pop(args.chat_id, None) is None:
            print("Chat rule not found", file=sys.stderr)
            return 1
        save_config(cfg, cdir)
        print("Removed chat rule")
        return 0
    return 2


def cmd_word(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cfg = load_config(cdir)
    if args.action == "list":
        print(json.dumps(cfg.keywords, ensure_ascii=False, indent=2))
        return 0
    if args.action == "add":
        word = args.word.strip()
        if not word:
            print("Keyword cannot be empty", file=sys.stderr)
            return 1
        if word not in cfg.keywords:
            cfg.keywords.append(word)
            save_config(cfg, cdir)
        print(f"Added keyword: {word}")
        return 0
    if args.action == "remove":
        if args.word not in cfg.keywords:
            print(f"Keyword not found: {args.word}", file=sys.stderr)
            return 1
        cfg.keywords.remove(args.word)
        save_config(cfg, cdir)
        print(f"Removed keyword: {args.word}")
        return 0
    return 2


def cmd_test(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    cfg = load_config(cdir)
    url = cfg.resolve_webhook_url()
    secret = cfg.resolve_webhook_secret()
    status, did = send_webhook(
        url=url,
        event_type="test",
        data={"test": True, "source": "beeper-webhook", "message": "Connectivity test"},
        webhook_format=cfg.webhook_format,
        secret=secret,
    )
    print(f"HTTP {status} (delivery_id={did})")
    return 0 if 200 <= status < 300 else 1


def cmd_watch(args: argparse.Namespace) -> int:
    cdir = _config_dir(args)
    sdir = _state_dir(args)
    cfg = load_config(cdir)

    if args.once:
        result = poll_once(cfg, state_dir=sdir, dry_run=args.dry_run)
        print(result)
        return 0

    interval = max(5, args.interval)
    print(f"Watching Beeper every {interval}s (Ctrl+C to stop)...")
    try:
        while True:
            try:
                result = poll_once(cfg, state_dir=sdir, dry_run=args.dry_run)
                if result != "idle":
                    print(result, flush=True)
            except Exception as exc:
                print(f"watch error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="beeper-webhook",
        description="Read-only Beeper Desktop API watcher and signed webhook bridge.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--config-dir", help="Override config directory (default: ~/.config/beeper-webhook)")
    p.add_argument("--state-dir", help="Override state directory (default: ~/.local/state/beeper-webhook)")

    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create initial configuration file")
    p_init.add_argument("--beeper-url", default="http://127.0.0.1:23373", help="Local Beeper Desktop API URL")
    p_init.add_argument("--format", choices=VALID_FORMATS, default="openbot", help="Webhook format")
    p_init.add_argument("--signal-only", action="store_true", help="Send change notifications without message text")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.json")
    p_init.set_defaults(func=cmd_init)

    p_status = sub.add_parser("status", help="Show current configuration and secret file status")
    p_status.set_defaults(func=cmd_status)

    p_net = sub.add_parser("network", help="Manage per-network alert modes")
    net_sub = p_net.add_subparsers(dest="action", required=True)
    net_sub.add_parser("list", help="List network rules")
    p_net_set = net_sub.add_parser("set", help="Set mode for a network (e.g. Discord, LINE, Slack)")
    p_net_set.add_argument("name", help="Network name")
    p_net_set.add_argument("mode", choices=VALID_MODES, help="Filter mode")
    p_net_rm = net_sub.add_parser("remove", help="Remove network rule (falls back to default_mode)")
    p_net_rm.add_argument("name", help="Network name")
    p_net.set_defaults(func=cmd_network)

    p_chat = sub.add_parser("chat", help="Manage per-chat alert overrides")
    chat_sub = p_chat.add_subparsers(dest="action", required=True)
    chat_sub.add_parser("list", help="List chat rules")
    p_chat_set = chat_sub.add_parser("set", help="Set mode for a specific chat ID")
    p_chat_set.add_argument("chat_id", help="Beeper chat ID")
    p_chat_set.add_argument("mode", choices=VALID_MODES, help="Filter mode")
    p_chat_rm = chat_sub.add_parser("remove", help="Remove chat override")
    p_chat_rm.add_argument("chat_id", help="Beeper chat ID")
    p_chat.set_defaults(func=cmd_chat)

    p_word = sub.add_parser("word", help="Manage important keywords")
    word_sub = p_word.add_subparsers(dest="action", required=True)
    word_sub.add_parser("list", help="List keywords")
    p_word_add = word_sub.add_parser("add", help="Add a keyword")
    p_word_add.add_argument("word", help="Keyword to add")
    p_word_rm = word_sub.add_parser("remove", help="Remove a keyword")
    p_word_rm.add_argument("word", help="Keyword to remove")
    p_word.set_defaults(func=cmd_word)

    p_test = sub.add_parser("test", help="Send a signed test event to the configured webhook")
    p_test.set_defaults(func=cmd_test)

    p_watch = sub.add_parser("watch", help="Watch Beeper for new messages and push matching alerts")
    p_watch.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    p_watch.add_argument("--interval", type=int, default=30, help="Polling interval in seconds (default: 30)")
    p_watch.add_argument("--dry-run", action="store_true", help="Evaluate rules without sending or saving state")
    p_watch.set_defaults(func=cmd_watch)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
