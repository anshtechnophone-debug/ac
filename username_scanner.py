#!/usr/bin/env python3
"""Telegram-controlled username availability scanner.

The service stays online and idle until the configured owner sends .start
in a private DM to the scanner account. It never assigns usernames.
"""
from __future__ import annotations

import asyncio
import csv
import os
import re
import time
from pathlib import Path

from telethon import TelegramClient, events, functions, types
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
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "s1dh7").strip().lstrip("@").casefold()
PROGRESS_EVERY = 300


def load_usernames() -> list[str]:
    if not INPUT_FILE.exists():
        raise RuntimeError(f"Missing {INPUT_FILE.name}")
    names: list[str] = []
    seen: set[str] = set()
    for raw in INPUT_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0]
        for token in re.split(r"[\s,]+", line.strip()):
            value = token.strip().lstrip("@")
            if value and value.casefold() not in seen:
                seen.add(value.casefold())
                names.append(value)
    return names


def load_completed() -> set[str]:
    done: set[str] = set()
    if RESULTS_FILE.exists():
        with RESULTS_FILE.open("r", newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("username"):
                    done.add(row["username"].casefold())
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


async def ensure_private_channel(client: TelegramClient):
    if CHANNEL_ID_FILE.exists():
        try:
            channel_id = int(CHANNEL_ID_FILE.read_text(encoding="utf-8").strip())
            entity = await client.get_entity(types.PeerChannel(channel_id))
            if isinstance(entity, types.Channel):
                print(f"Reusing private check channel (ID {entity.id}).", flush=True)
                return entity
        except Exception as exc:
            print(f"[WARN] Could not reuse private channel: {exc}", flush=True)

    created = await client(functions.channels.CreateChannelRequest(
        title="Username Availability Check (Private)",
        about="Private channel used only for username availability checks.",
        broadcast=True,
        megagroup=False,
    ))
    channel = next((chat for chat in created.chats if isinstance(chat, types.Channel)), None)
    if channel is None:
        raise RuntimeError("Telegram did not return the private check channel.")
    CHANNEL_ID_FILE.write_text(str(channel.id), encoding="utf-8")
    print("Created private check channel; no username will be assigned.", flush=True)
    return channel


async def main() -> None:
    try:
        api_id = int(os.environ["TELEGRAM_API_ID"].strip())
        api_hash = os.environ["TELEGRAM_API_HASH"].strip()
    except (KeyError, ValueError):
        raise SystemExit("Set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env")

    try:
        rate = float(os.environ.get("CHECKS_PER_SECOND", "1"))
    except ValueError:
        rate = 1.0
    if not 0.1 <= rate <= 2:
        raise SystemExit("CHECKS_PER_SECOND must be between 0.1 and 2.")

    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
    await client.start()
    try:
        me = await client.get_me()
        print(f"Logged in as {getattr(me, 'username', None) or me.id}", flush=True)

        owner = await client.get_entity(OWNER_USERNAME)
        if not getattr(owner, "username", None) or owner.username.casefold() != OWNER_USERNAME:
            raise RuntimeError(f"Could not verify owner @{OWNER_USERNAME}.")
        owner_id = owner.id
        channel = await ensure_private_channel(client)

        start_event = asyncio.Event()
        stop_event = asyncio.Event()
        state = {"active": False}
        queue = [name for name in load_usernames() if name.casefold() not in load_completed()]
        print(
            f"Service ready; {len(queue):,} usernames pending. Waiting for .start from @{OWNER_USERNAME}.",
            flush=True,
        )
        await client.send_message(owner, "🟢 Username checker service is online and waiting. Send .start to begin.")

        async def command_handler(event):
            if not event.is_private or event.out:
                return
            sender = await event.get_sender()
            if not sender or sender.id != owner_id:
                return
            command = (event.raw_text or "").strip().casefold()
            if command == ".start":
                if state["active"] or start_event.is_set():
                    await event.reply("⏳ Scanner is already running or starting.")
                    return
                if not queue:
                    await event.reply("✅ No pending usernames. Add more to usernames.txt and restart the service.")
                    return
                stop_event.clear()
                start_event.set()
                await event.reply(f"🟢 Scanner started. {len(queue):,} usernames are pending.")
            elif command == ".stop":
                if not state["active"] and not start_event.is_set():
                    await event.reply("ℹ️ Scanner is already idle.")
                    return
                start_event.clear()
                stop_event.set()
                await event.reply("🟠 Stop requested. The current Telegram check will finish, then scanning will pause.")

        client.add_event_handler(command_handler, events.NewMessage(incoming=True))

        async def scan_worker():
            nonlocal queue
            interval = 1.0 / rate
            while True:
                await start_event.wait()
                start_event.clear()
                stop_event.clear()
                state["active"] = True
                checked = available = occupied = invalid = collectible = unknown = 0
                last_request_start = 0.0
                await client.send_message(owner, "🟢 Scan is now running.")
                try:
                    while queue and not stop_event.is_set():
                        username = queue[0]
                        if not USERNAME_RE.fullmatch(username):
                            append_result(username, "invalid_format")
                            invalid += 1
                            checked += 1
                            queue.pop(0)
                            print(f"[INVALID] {username}", flush=True)
                        else:
                            while not stop_event.is_set():
                                delay = interval - (time.monotonic() - last_request_start)
                                if last_request_start and delay > 0:
                                    await asyncio.sleep(delay)
                                if stop_event.is_set():
                                    break
                                last_request_start = time.monotonic()
                                try:
                                    result = await client(functions.channels.CheckUsernameRequest(
                                        channel=channel, username=username
                                    ))
                                    status = "available" if result else "occupied"
                                    append_result(username, status)
                                    if result:
                                        available += 1
                                        append_available(username)
                                        await client.send_message(owner, f"✅ Available username: @{username}")
                                        print(f"[AVAILABLE] @{username}", flush=True)
                                    else:
                                        occupied += 1
                                        print(f"[TAKEN] @{username}", flush=True)
                                    checked += 1
                                    queue.pop(0)
                                    break
                                except UsernameOccupiedError:
                                    append_result(username, "occupied")
                                    occupied += 1
                                    checked += 1
                                    queue.pop(0)
                                    print(f"[TAKEN] @{username}", flush=True)
                                    break
                                except UsernameInvalidError:
                                    append_result(username, "invalid")
                                    invalid += 1
                                    checked += 1
                                    queue.pop(0)
                                    print(f"[INVALID] @{username}", flush=True)
                                    break
                                except UsernamePurchaseAvailableError:
                                    append_result(username, "collectible")
                                    collectible += 1
                                    checked += 1
                                    queue.pop(0)
                                    print(f"[COLLECTIBLE] @{username}", flush=True)
                                    break
                                except FloodWaitError as exc:
                                    wait_seconds = int(exc.seconds)
                                    await client.send_message(
                                        owner,
                                        f"⏳ Telegram requested a {wait_seconds}s cooldown. Scanner will resume after it."
                                    )
                                    print(f"[FLOOD_WAIT] {wait_seconds}s", flush=True)
                                    await asyncio.sleep(wait_seconds + 1)
                                except RPCError as exc:
                                    append_result(username, "unknown")
                                    unknown += 1
                                    checked += 1
                                    queue.pop(0)
                                    print(f"[API_ERROR] {username}: {type(exc).__name__}: {exc}", flush=True)
                                    break

                        if checked and checked % PROGRESS_EVERY == 0:
                            report = (
                                f"📊 Username scan progress\n"
                                f"Checked this run: {checked:,}\n"
                                f"Available: {available:,}\n"
                                f"Taken: {occupied:,}\n"
                                f"Invalid: {invalid:,}\n"
                                f"Collectible: {collectible:,}\n"
                                f"API errors: {unknown:,}\n"
                                f"Remaining: {len(queue):,}"
                            )
                            await client.send_message(owner, report)
                            print(f"[PROGRESS] {checked:,} checked", flush=True)

                    if stop_event.is_set():
                        await client.send_message(
                            owner,
                            f"🟠 Scan paused. Checked this run: {checked:,}. Remaining: {len(queue):,}. Send .start to resume."
                        )
                    elif not queue:
                        await client.send_message(
                            owner,
                            f"🏁 Scan complete. Checked: {checked:,}\nAvailable: {available:,}\nTaken: {occupied:,}\nInvalid: {invalid:,}\nCollectible: {collectible:,}\nAPI errors: {unknown:,}"
                        )
                except Exception as exc:
                    print(f"[WORKER_ERROR] {type(exc).__name__}: {exc}", flush=True)
                    await client.send_message(owner, f"⚠️ Scanner paused after an error: {type(exc).__name__}: {exc}")
                finally:
                    state["active"] = False
                    stop_event.clear()

        await scan_worker()
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
