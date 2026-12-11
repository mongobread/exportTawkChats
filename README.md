# exportTawkChats

A Python script for bulk-exporting chat transcripts from the tawk.to REST API v1 (`chat.list` / `chat.get`). Because `chat.list` caps responses at 50 chats without cursor pagination, the script scans a date range in chunks and recursively bisects busy windows down to 1 second so no chats are missed.

## Features (v0.2.0)

- Pre-flight credential check via `agent.me` using HTTP Basic Auth
- 30-day initial scan windows with recursive bisection when a window hits the 50-chat cap
- Basic HTTP `429` rate-limit backoff using `Retry-After`
- Deduplicated JSON archive (`tawk_chats_<PROPERTY_ID>.json`) and 7-column message-level CSV (`tawk_chats_<PROPERTY_ID>.csv`)
- Optional `chat.get` hydration (`FETCH_VIA_CHAT_GET = True`) if `chat.list` omits message arrays

## Requirements

- Python 3.10+
- `requests`

## Setup

**macOS / Linux (Zsh / Bash):**
```zsh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests