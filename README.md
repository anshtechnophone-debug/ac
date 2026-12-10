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

The default target is 1 check per second, configurable with `CHECKS_PER_SECOND` (accepted range: 0.1–2). This is only a pacing target, **not a guaranteed Telegram quota**. Telegram may impose stricter limits at any time. The scanner does not attempt to bypass Telegram limits.

When Telegram returns `FloodWaitError`, the scanner:
- Saves the absolute cooldown deadline in `scanner_state.json` before waiting.
- Waits until Telegram's requested cooldown has expired, including after a process or VPS restart.
- Keeps the current username pending and retries it only after the cooldown.
- Doubles the interval between checks after a flood-wait, up to one check every 10 seconds.
- Honors `.stop` during a cooldown without deleting the saved deadline.

The state file is local runtime data and must not be committed. If it becomes unreadable, the scanner fails closed rather than issuing another username check.

A slower starting pace can be configured with:

```bash
CHECKS_PER_SECOND=0.2
```

Lower pacing may reduce the likelihood of rate limits, but it cannot guarantee that Telegram will not impose one.

## Results and progress

Available usernames are appended to `available.txt` and sent to your Telegram Saved Messages. Progress reports are sent at 100, 500, 1,000, 2,000, 3,000, 5,000 checks, then every additional 5,000. `results.csv` is flushed after each result, so restarting skips names already recorded.

The script checks **channel username** availability, not every possible username type. A result can change before you act on it; verify directly in Telegram before relying on it. The script does not claim, reserve, or assign usernames.
