"""Configuration and private secret loading for beeper-webhook."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

VALID_MODES = ("all", "important", "off")
VALID_FORMATS = ("openbot", "generic")

DEFAULT_KEYWORDS = [
    "urgent",
    "asap",
    "deadline",
    "reschedule",
    "cancelled",
    "canceled",
    "emergency",
    "至急",
    "緊急",
    "期限",
    "締切",
    "変更",
    "中止",
]


def default_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "beeper-webhook"


def default_state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "beeper-webhook"


def read_private_file(path: Path, label: str) -> str:
    if not path.exists():
        raise FileNotFoundError(f"{label} not found: {path}")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(f"{label} must have mode 0600 (run: chmod 600 {path})")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError(f"{label} is empty: {path}")
    return value


def atomic_write_json(path: Path, data: dict[str, Any], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        tmp.write("\n")
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp_path = tmp.name
    os.chmod(tmp_path, mode)
    os.replace(tmp_path, path)


@dataclass
class Config:
    beeper_base_url: str = "http://127.0.0.1:23373"
    beeper_token_file: str = ""
    webhook_url_file: str = ""
    webhook_secret_file: str = ""
    webhook_format: str = "openbot"
    event_type: str = "beeper"
    signal_only: bool = False
    default_mode: str = "important"
    networks: dict[str, str] = field(default_factory=dict)
    chats: dict[str, str] = field(default_factory=dict)
    keywords: list[str] = field(default_factory=lambda: list(DEFAULT_KEYWORDS))
    batch_wait_seconds: int = 20
    cooldown_seconds: int = 60
    max_excerpt_chars: int = 200
    max_chats_per_batch: int = 10

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "beeper": {
                "base_url": self.beeper_base_url,
                "token_file": self.beeper_token_file,
            },
            "webhook": {
                "url_file": self.webhook_url_file,
                "secret_file": self.webhook_secret_file,
                "format": self.webhook_format,
                "event_type": self.event_type,
                "signal_only": self.signal_only,
            },
            "rules": {
                "default_mode": self.default_mode,
                "networks": dict(sorted(self.networks.items())),
                "chats": dict(sorted(self.chats.items())),
                "keywords": list(self.keywords),
                "batch_wait_seconds": self.batch_wait_seconds,
                "cooldown_seconds": self.cooldown_seconds,
                "max_excerpt_chars": self.max_excerpt_chars,
                "max_chats_per_batch": self.max_chats_per_batch,
            },
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], config_dir: Path) -> Config:
        beeper = raw.get("beeper") or {}
        webhook = raw.get("webhook") or {}
        rules = raw.get("rules") or {}

        fmt = str(webhook.get("format", "openbot"))
        if fmt not in VALID_FORMATS:
            raise ValueError(f"Unsupported webhook.format: {fmt}")

        default_mode = str(rules.get("default_mode", "important"))
        if default_mode not in VALID_MODES:
            raise ValueError(f"Unsupported rules.default_mode: {default_mode}")

        networks: dict[str, str] = {}
        for k, v in (rules.get("networks") or {}).items():
            if v not in VALID_MODES:
                raise ValueError(f"Invalid mode for network {k!r}: {v}")
            networks[str(k)] = str(v)

        chats: dict[str, str] = {}
        for k, v in (rules.get("chats") or {}).items():
            if v not in VALID_MODES:
                raise ValueError(f"Invalid mode for chat {k!r}: {v}")
            chats[str(k)] = str(v)

        keywords = [str(w) for w in (rules.get("keywords") if "keywords" in rules else DEFAULT_KEYWORDS) if str(w).strip()]

        return cls(
            beeper_base_url=str(beeper.get("base_url", "http://127.0.0.1:23373")).rstrip("/"),
            beeper_token_file=str(beeper.get("token_file") or (config_dir / "beeper.token")),
            webhook_url_file=str(webhook.get("url_file") or (config_dir / "webhook.url")),
            webhook_secret_file=str(webhook.get("secret_file") or (config_dir / "webhook.secret")),
            webhook_format=fmt,
            event_type=str(webhook.get("event_type", "beeper")),
            signal_only=bool(webhook.get("signal_only", False)),
            default_mode=default_mode,
            networks=networks,
            chats=chats,
            keywords=keywords,
            batch_wait_seconds=max(0, min(300, int(rules.get("batch_wait_seconds", 20)))),
            cooldown_seconds=max(0, min(600, int(rules.get("cooldown_seconds", 60)))),
            max_excerpt_chars=max(40, min(1000, int(rules.get("max_excerpt_chars", 200)))),
            max_chats_per_batch=max(1, min(50, int(rules.get("max_chats_per_batch", 10)))),
        )

    def resolve_beeper_token(self) -> str:
        env_val = os.environ.get("BEEPER_API_TOKEN", "").strip()
        if env_val:
            return env_val
        return read_private_file(Path(self.beeper_token_file).expanduser(), "Beeper API token")

    def resolve_webhook_url(self) -> str:
        env_val = os.environ.get("BEEPER_WEBHOOK_URL", "").strip()
        if env_val:
            return env_val
        return read_private_file(Path(self.webhook_url_file).expanduser(), "Webhook URL")

    def resolve_webhook_secret(self) -> str | None:
        env_val = os.environ.get("BEEPER_WEBHOOK_SECRET", "").strip()
        if env_val:
            return env_val
        path = Path(self.webhook_secret_file).expanduser()
        if self.webhook_format == "generic" and not path.exists():
            return None
        return read_private_file(path, "Webhook signing secret")


def load_config(config_dir: Path | None = None) -> Config:
    cdir = config_dir or default_config_dir()
    path = cdir / "config.json"
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path} (run 'beeper-webhook init' first)")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Config.from_dict(raw, cdir)


def save_config(cfg: Config, config_dir: Path | None = None) -> Path:
    cdir = config_dir or default_config_dir()
    path = cdir / "config.json"
    atomic_write_json(path, cfg.to_dict(), mode=0o600)
    return path
