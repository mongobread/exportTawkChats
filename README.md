# exportTawkChats

A resumable Python bulk exporter for the tawk.to REST API v1 (`chat.list` / `chat.get`). Because `chat.list` caps responses at 50 chats without cursor pagination, the script scans a date range using adaptive windows, displays a live terminal progress bar, saves progress to disk after every slice, and resumes cleanly after `Ctrl+C`, rate limits, or system sleep.

## Features (v0.4.0)

- Pre-flight credential check via `agent.me` using HTTP Basic Auth
- Live single-line terminal progress bar with timeline completion percentage and per-second `429` countdown
- Crash-safe atomic checkpoints (`tawk_checkpoint_<PROPERTY_ID>.json`) and incremental `.jsonl` streaming
- Adaptive window sizing (`6h`–`336h`) with bisection strictly when `total > 50`
- Uncapped HTTP `429` `Retry-After` handling (`+2s` buffer) plus separate network/`5xx` retries
- Responsive `Ctrl+C` pausing and resumable Phase 2 (`chat.get`) hydration
- Deduplicated JSON archive (`tawk_chats_<PROPERTY_ID>.json`) and 7-column message-level CSV (`tawk_chats_<PROPERTY_ID>.csv`)

## Requirements

- Python 3.10+
- `requests`

## Setup

**macOS / Linux (Zsh / Bash):**
```zsh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install requests
```

## Configuration

Edit the constants at the top of `exportTawkChats.py` before running:

- `PROPERTY_ID` — your 24-character tawk.to Property ID
- `EXPORT_START` — UTC start date (default: `2025-02-01`)
- `START_CHUNK_HOURS` / `MIN_CHUNK_HOURS` / `MAX_CHUNK_HOURS` — adaptive window bounds (default: `72` / `6` / `336`)
- `FETCH_VIA_CHAT_GET` — set to `True` only if `chat.list` omits message text (Phase 1 stays cached on disk)

## Usage

**macOS / Linux:**
```zsh
export TAWK_API_KEY="YOUR_API_KEY"
caffeinate -i python exportTawkChats.py
```

**Windows (PowerShell):**
```powershell
$env:TAWK_API_KEY = "YOUR_API_KEY"
python exportTawkChats.py
```

Press **`Ctrl + C`** (`Control + C` on macOS) anytime to pause cleanly—re-running the script resumes from the last saved checkpoint.

## Output & Checkpoint Files

- `tawk_checkpoint_<PROPERTY_ID>.json` — atomic resume state
- `tawk_list_<PROPERTY_ID>.jsonl` — streamed Phase 1 (`chat.list`) cache
- `tawk_full_<PROPERTY_ID>.jsonl` — streamed Phase 2 (`chat.get`) cache (when enabled)
- `tawk_chats_<PROPERTY_ID>.json` — final deduplicated JSON archive
- `tawk_chats_<PROPERTY_ID>.csv` — flattened 7-column message-level CSV

## Changelog

See [CHANGELOG.md](./CHANGELOG.md) for the full version history.