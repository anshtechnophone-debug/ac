#!/usr/bin/env python3
"""Private-channel Telegram username availability scanner.

Checks channel usernames with Telegram's channels.checkUsername method.
It never assigns a username or makes the channel public.
"""
from __future__ import annotations

import asyncio
import csv
import os
import re
import time
from pathlib import Path

from telethon import TelegramClient, functions, types
from telethon.errors import (
    FloodWaitError, RPCError, UsernameInvalidError, UsernameOccupiedError,
    UsernamePurchaseAvailableError,
)

BASE = Path(__file__).resolve().parent
INPUT_FILE = BASE / "usernames.txt"
AVAILABLE_FILE = BASE / "available.txt"
RESULTS_FILE = BASE / "results.csv"
SESSION_FILE = BASE / "scanner_session"
CHANNEL_ID_FILE = BASE / "private_channel_id.txt"
PROGRESS_MARKS = (100, 500, 1_000, 2_000, 3_000, 5_000)
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def load_usernames() -> list[str]:
    if not INPUT_FILE.exists():
        INPUT_FILE.write_text("# One username per line; @ is optional\n", encoding="utf-8")
        print(f"Add usernames to {INPUT_FILE.name}, then run again.")
        raise SystemExit(0)

    names: list[str] = []
    seen: set[str] = set()
    for raw in INPUT_FILE.read_text(encoding="utf-8").splitlines():
        # Allow one username per line OR multiple usernames separated by
        # spaces, tabs, or commas. A # starts a comment for the rest of a line.
        line = raw.split("#", 1)[0]
        for token in re.split(r"[\s,]+", line.strip()):
            value = token.strip().lstrip("@")
            if not value:
                continue
            key = value.casefold()
            if key not in seen:
                seen.add(key)
                names.append(value)
    return names


def load_completed() -> set[str]:
    done: set[str] = set()
    if RESULTS_FILE.exists():
        with RESULTS_FILE.open("r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("username"):
                    done.add(row["username"].lower())
    return done


def append_result(username: str, status: str) -> None:
    new_file = not RESULTS_FILE.exists()
    with RESULTS_FILE.open("a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(["username", "status", "checked_at_utc"])
        writer.writerow([username, status, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())])
        f.flush()


def append_available(username: str) -> None:
    with AVAILABLE_FILE.open("a", encoding="utf-8") as f:
        f.write(username + "\n")
        f.flush()


async def send_saved(client: TelegramClient, message: str) -> None:
    try:
        await client.send_message("me", message)
    except Exception as exc:
        print(f"[WARN] Could not send Saved Messages update: {exc}")


async def main() -> None:
    try:
        api_id = int(os.environ.get("TELEGRAM_API_ID", "").strip())
    except ValueError:
        print("Set TELEGRAM_API_ID to the API ID from my.telegram.org.")
        raise SystemExit(1)
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_hash:
        print("Set TELEGRAM_API_HASH to the API hash from my.telegram.org.")
        raise SystemExit(1)

    try:
        rate = float(os.environ.get("CHECKS_PER_SECOND", "10"))
    except ValueError:
        rate = 10.0
    if not 0.1 <= rate <= 10:
        print("CHECKS_PER_SECOND must be between 0.1 and 10.")
        raise SystemExit(1)
    interval = 1.0 / rate

    usernames = load_usernames()
    if not usernames:
        print("usernames.txt is empty.")
        return

    completed = load_completed()
    queue = [name for name in usernames if name.lower() not in completed]
    print(f"Loaded {len(usernames)} usernames; {len(completed)} already recorded; {len(queue)} remaining.")
    if not queue:
        print("Nothing new to check.")
        return

    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
    await client.start()
    try:
        me = await client.get_me()
        print(f"Logged in as {getattr(me, 'username', None) or me.id}")

        # Reuse the same private broadcast channel after restarts when possible.
        channel = None
        if CHANNEL_ID_FILE.exists():
            try:
                channel_id = int(CHANNEL_ID_FILE.read_text(encoding="utf-8").strip())
                candidate = await client.get_entity(types.PeerChannel(channel_id))
                if isinstance(candidate, types.Channel):
                    channel = candidate
                    print(f"Reusing private check channel (ID {channel.id}).")
            except Exception as exc:
                print(f"[WARN] Could not reuse saved private channel: {exc}")

        if channel is None:
            created = await client(functions.channels.CreateChannelRequest(
                title="Username Availability Check (Private)",
                about="Private channel used only for username availability checks.",
                broadcast=True,
                megagroup=False,
            ))
            channel = next((chat for chat in created.chats if isinstance(chat, types.Channel)), None)
            if channel is None:
                raise RuntimeError("Telegram did not return the newly created channel.")
            CHANNEL_ID_FILE.write_text(str(channel.id), encoding="utf-8")
            print("Created and saved a private channel. No username will be assigned to it.")

        checked = 0
        available = 0
        occupied = 0
        invalid = 0
        unknown = 0
        collectible = 0
        next_mark_index = 0
        next_mark = PROGRESS_MARKS[next_mark_index] if next_mark_index < len(PROGRESS_MARKS) else 10_000
        last_request_start = 0.0

        for username in queue:
            if not USERNAME_RE.fullmatch(username):
                status = "invalid_format"
                invalid += 1
                checked += 1
                append_result(username, status)
                print(f"[INVALID] {username}")
            else:
                while True:
                    delay = interval - (time.monotonic() - last_request_start)
                    if last_request_start and delay > 0:
                        await asyncio.sleep(delay)
                    last_request_start = time.monotonic()
                    try:
                        is_available = await client(functions.channels.CheckUsernameRequest(
                            channel=channel,
                            username=username,
                        ))
                        status = "available" if is_available else "occupied"
                        if is_available:
                            available += 1
                            append_available(username)
                            await send_saved(client, f"✅ Available username: @{username}")
                            print(f"[AVAILABLE] @{username}")
                        else:
                            occupied += 1
                            print(f"[TAKEN] @{username}")
                        append_result(username, status)
                        checked += 1
                        break
                    except UsernameOccupiedError:
                        occupied += 1
                        append_result(username, "occupied")
                        checked += 1
                        print(f"[TAKEN] @{username}")
                        break
                    except UsernameInvalidError:
                        invalid += 1
                        append_result(username, "invalid")
                        checked += 1
                        print(f"[INVALID] @{username}")
                        break
                    except FloodWaitError as exc:
                        wait_seconds = int(exc.seconds)
                        notice = (
                            f"⏳ Telegram FloodWait: {wait_seconds}s. "
                            "Scanner paused and will resume after Telegram's wait period."
                        )
                        print(notice)
                        await asyncio.sleep(wait_seconds + 1)
                        # Retry this same username after the server-mandated pause.
                    except UsernamePurchaseAvailableError:
                        collectible += 1
                        append_result(username, "collectible")
                        checked += 1
                        print(f"[COLLECTIBLE] @{username} (not available for ordinary assignment)")
                        break
                    except RPCError as exc:
                        unknown += 1
                        append_result(username, "unknown")
                        checked += 1
                        error_text = f"⚠️ Telegram API error for @{username}: {type(exc).__name__}: {exc}"
                        print(error_text)
                        break

            while checked >= next_mark:
                report = (
                    f"📊 Username scan progress\n"
                    f"Checked this run: {checked:,}\n"
                    f"Available: {available:,}\n"
                    f"Occupied: {occupied:,}\n"
                    f"Invalid: {invalid:,}\n"
                    f"Collectible: {collectible:,}\n"
                    f"Unknown/errors: {unknown:,}"
                )
                print(f"[PROGRESS] {checked:,} checked")
                next_mark_index += 1
                next_mark = (
                    PROGRESS_MARKS[next_mark_index]
                    if next_mark_index < len(PROGRESS_MARKS)
                    else next_mark + 5_000
                )

        final = (
            "🏁 Username scan finished\n"
            f"Checked this run: {checked:,}\n"
            f"Available: {available:,}\n"
            f"Occupied: {occupied:,}\n"
            f"Invalid: {invalid:,}\n"
            f"Collectible: {collectible:,}\n"
            f"Unknown/errors: {unknown:,}\n"
            "Available usernames are saved in available.txt."
        )
        print(final)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped. Completed results are saved; run again to resume.")
