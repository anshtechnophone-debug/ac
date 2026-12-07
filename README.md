# Telegram Username Availability Scanner

A standalone Python script that checks whether usernames can be used by a **channel** through Telegram's MTProto API. It creates one private broadcast channel as the check target, but never assigns a username to it or makes it public.

## Files

- `username_scanner.py` — scanner
- `usernames.txt` — input list, one username per line (`@` optional)
- `available.txt` — usernames reported available
- `results.csv` — persistent results; completed names are skipped on the next run
- `scanner_session.session` — local Telegram login session (ignored by Git)

## Setup

Requires Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create your Telegram API credentials through Telegram's official developer portal, then set them in the shell (do not commit them):

```bash
export TELEGRAM_API_ID="YOUR_API_ID"
export TELEGRAM_API_HASH="YOUR_API_HASH"
```

Add usernames to `usernames.txt`, then run:

```bash
python username_scanner.py
```

On first run, Telethon asks for your phone number, login code, and (if enabled) 2-step verification password. The local session file keeps you signed in for later runs. Treat that file like a password and never upload it.

## Rate and FloodWait behavior

The default target is 10 checks per second, configurable with `CHECKS_PER_SECOND` (accepted range: 0.1–10). This is only a requested pacing target, **not a guaranteed Telegram quota**. Telegram may impose stricter limits at any time. When Telegram returns `FloodWaitError`, the scanner reports the required wait in Saved Messages, waits for the server-specified period, and retries the same username. It does not attempt to bypass Telegram limits. If Telegram rate-limits the account, actual throughput will be lower.

For a slower run:

```bash
CHECKS_PER_SECOND=1 python username_scanner.py
```

## Results and progress

Available usernames are appended to `available.txt` and sent to your Telegram Saved Messages. Progress reports are sent at 100, 500, 1,000, 2,000, 3,000, 5,000 checks, then every additional 5,000. `results.csv` is flushed after each result, so restarting skips names already recorded.

The script checks **channel username** availability, not every possible username type. A result can change before you act on it; verify directly in Telegram before relying on it. The script does not claim, reserve, or assign usernames.
