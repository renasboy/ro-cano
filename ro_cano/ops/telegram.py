"""Telegram for paper trading. No exchange keys or strategy imports."""

import argparse
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from queue import Full, Queue
from string import Formatter
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

CONFIG = Path("etc/notifications.toml")
SESSION = {"strategy", "session_id", "market", "time"}
ORDER = SESSION | {"side", "percentage"}
FILL = ORDER | {"amount", "price", "notional", "fee", "realized"}
FIELDS = {
    "buy_filled": FILL,
    "sell_filled": FILL,
    "order_rejected": ORDER | {"reason"},
    "order_expired": ORDER | {"reason"},
    "risk_pause": SESSION | {"reason"},
    "strategy_failed": SESSION | {"error"},
    "settlement_failed": SESSION | {"error"},
    "health_alert": {"status"},
    "health_recovered": {"status"},
    "test": set(),
}
LEGACY = {"risk_pause", "health_alert", "health_recovered"}


class Problem(Exception):
    """Only fixed, non-secret diagnostics may reach the console."""


def validate(name, template):
    if not isinstance(template, str) or not template.strip() or len(template) > 2000:
        raise Problem(f"Invalid messages.{name}: use 1–2000 characters")
    try:
        for _, field, spec, conversion in Formatter().parse(template):
            if field is not None and (field not in FIELDS[name] or spec or conversion):
                raise Problem(f"Invalid field in messages.{name}; see docs/telegram.md")
    except ValueError:
        raise Problem(f"Invalid braces in messages.{name}") from None


@dataclass(frozen=True)
class Settings:
    enabled: bool
    chat: str
    events: set
    messages: dict

    def render(self, name, **values):
        if self.enabled and (name in self.events or name == "test"):
            return self.messages[name].format_map(values)[:2000]
        return None


def settings():
    # Keep installations predating the TOML file working without opting them
    # into new order notifications. An explicit TOML file always wins.
    legacy = not CONFIG.exists()
    try:
        data = {} if legacy else tomllib.loads(CONFIG.read_text(encoding="utf-8"))
        defaults = tomllib.loads(
            CONFIG.with_name("notifications.example.toml").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raise Problem(
            "Cannot read notification TOML; check syntax and permissions"
        ) from None
    if data.keys() - {"telegram", "events", "messages"}:
        raise Problem("Unknown notification section; keep tokens in .env")
    bot, flags, messages = (
        data.get(key, {}) for key in ("telegram", "events", "messages")
    )
    if not all(isinstance(table, dict) for table in (bot, flags, messages)):
        raise Problem("Expected [telegram], [events] and [messages] tables")
    if (
        bot.keys() - {"enabled", "chat_id"}
        or flags.keys() - (FIELDS.keys() - {"test"})
        or messages.keys() - FIELDS.keys()
    ):
        raise Problem("Unknown notification setting; see docs/telegram.md")
    enabled = bot.get("enabled", legacy and bool(os.getenv("TELEGRAM_TOKEN")))
    if type(enabled) is not bool or any(type(v) is not bool for v in flags.values()):
        raise Problem("Use true or false for Telegram and event switches")
    chat = str(bot.get("chat_id", os.getenv("TELEGRAM_CHAT", "")))
    if (enabled or chat not in ("", "0")) and not re.fullmatch(
        r"-?[1-9][0-9]{0,18}", chat
    ):
        raise Problem("Set a nonzero numeric chat_id in etc/notifications.toml")
    templates = defaults["messages"] | messages
    for name, template in templates.items():
        validate(name, template)
    events = (
        LEGACY if legacy else {k for k, v in (defaults["events"] | flags).items() if v}
    )
    return Settings(enabled, chat, events, templates)


def token():
    value = os.getenv("TELEGRAM_TOKEN", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", value):
        raise Problem("Set TELEGRAM_TOKEN in .env and run ./bin/telegram apply")
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(method, **params):
    secret = token()
    url = f"https://api.telegram.org/bot{secret}/{method}"
    try:
        with build_opener(NoRedirect).open(
            url, urlencode(params).encode(), timeout=12
        ) as response:
            result = json.load(response)
        if result.get("ok") is True:
            return result["result"]
    except HTTPError as exc:
        if exc.code in (401, 404):
            raise Problem(
                "Telegram rejected the token. Check .env and run apply."
            ) from None
        if exc.code == 409:
            raise Problem(
                "Another poller or webhook is active. Use a dedicated bot."
            ) from None
        if exc.code in (400, 403):
            raise Problem(
                "Telegram rejected the request. Check the chat ID and send /start to the bot."
            ) from None
    except Exception:
        pass
    raise Problem("Telegram request failed. Check connectivity and retry.")


def send(chat, message):
    if not message or not message.strip():
        raise Problem("Empty Telegram message")
    request("sendMessage", chat_id=chat, text=message[:2000])


def discover(kind, match, wait):
    """Report only IDs and chat types. Never confirm or delete updates."""
    updates = request("getUpdates", timeout=wait, limit=100)
    chats = {}
    for update in updates:
        msg = update.get("message") or update.get("channel_post")
        if not msg or (match and msg.get("text") != match):
            continue
        chat = msg["chat"]
        if kind != "all" and chat["type"] != kind:
            continue
        if type(chat["id"]) is int and chat["type"] in (
            "private",
            "group",
            "supergroup",
            "channel",
        ):
            chats[chat["id"]] = chat["type"]
    if not chats:
        raise Problem(
            "No matching chat. Send /start to your bot and retry. Check filters and webhooks."
        )
    for identifier, kind in chats.items():
        print(f"{kind}: {identifier}")
    if len(chats) > 1:
        print("Multiple chats. Use --match with a unique message to identify yours.")


def main():
    parser = argparse.ArgumentParser(description="Ro Cano paper Telegram tools")
    commands = parser.add_subparsers(dest="command", required=True)
    chats = commands.add_parser(
        "chat-id", help="List chat IDs without printing messages"
    )
    chats.add_argument(
        "--type",
        choices=["all", "private", "group", "supergroup", "channel"],
        default="all",
    )
    chats.add_argument("--match", help="Only show chats that sent this exact text")
    chats.add_argument(
        "--wait", type=int, choices=range(0, 9), default=0, metavar="SECONDS"
    )
    check = commands.add_parser(
        "check", help="Validate settings and verify the bot without sending"
    )
    check.add_argument("--offline", action="store_true", help="Validate TOML only")
    test = commands.add_parser("test", help="Send one test to the configured chat")
    test.add_argument("--message", help="Override the test template once")
    args = parser.parse_args()
    try:
        if args.command == "chat-id":
            discover(args.type, args.match, args.wait)
            return
        config = settings()
        if args.command == "check":
            print("Notification configuration valid.")
            if not config.enabled:
                print(
                    "Telegram is disabled. Set enabled = true in etc/notifications.toml."
                )
            else:
                print("Enabled events:", ", ".join(sorted(config.events)) or "none")
            if not args.offline:
                bot = request("getMe")
                print(
                    f"Bot verified: @{bot['username']}. Use test to confirm delivery."
                )
        else:
            if not config.enabled:
                raise Problem(
                    "Telegram is disabled. Set enabled = true in etc/notifications.toml."
                )
            message = (
                args.message if args.message is not None else config.render("test")
            )
            send(config.chat, message)
            print("Telegram accepted the test. Check your chat.")
    except Problem as error:
        sys.exit(str(error))
    except Exception:
        sys.exit("Invalid Telegram response or configuration. Check your setup.")


class Sender:
    """One bounded, best-effort queue per executor. Never wait on Telegram."""

    def __init__(self):
        self.queue = Queue(maxsize=128)
        self.failed = set()
        Thread(target=self.deliver, daemon=True).start()

    def submit(self, name, **values):
        try:
            config = settings()
            text = config.render(name, **values)
            if text:
                self.queue.put_nowait((config.chat, text))
        except Full:
            print("Telegram queue full; dropping paper notification", file=sys.stderr)
        except Exception:
            print(
                "Invalid notification configuration; see bin/telegram check --offline",
                file=sys.stderr,
            )

    def deliver(self):
        while True:
            chat, text = self.queue.get()
            try:
                send(chat, text)
            except Exception:
                print(
                    "Telegram delivery failed; see bin/telegram check", file=sys.stderr
                )
            finally:
                self.queue.task_done()

    def on_failure(self, notification):
        # The runner has no bot credentials. Only pass known, bounded fields.
        try:
            data = json.loads(notification.payload)
            if not all(
                isinstance(data[k], str) and data[k].isidentifier()
                for k in ("strategy", "error")
            ):
                return
            self.submit(
                "strategy_failed",
                strategy=data["strategy"],
                error=data["error"],
                session_id=int(data["session_id"]),
                market=data["market"],
                time=data["time"],
            )
        except (ValueError, KeyError, TypeError):
            print("Ignored invalid paper failure notification", file=sys.stderr)


if __name__ == "__main__":
    main()
