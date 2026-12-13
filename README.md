# exportTawkChats

A resumable Python bulk exporter for the tawk.to REST API v1 (`chat.list` / `chat.get`). Because `chat.list` caps responses at 50 chats without cursor pagination, the script scans a date range using adaptive windows, tracks live progress, elapsed time, and ETA, saves progress to disk after every slice, and outputs an end-of-run summary report.

## Features (v0.6.0)

- Pre-flight credential check via `agent.me` using HTTP Basic Auth
- Live single-line terminal progress bar with completion percentage, cumulative elapsed clock (`HH:MM:SS`), session-pace `ETA`, and per-second `429` countdown
- Crash-safe atomic checkpoints (`tawk_checkpoint_<PROPERTY_ID>.json`) with persistent runtime, API call, split, and rate-limit statistics
- Incremental `.jsonl` streaming and adaptive window sizing (`6h`–`336h`) splitting strictly when `total > 50`
- Uncapped HTTP `429` `Retry-After` handling (`+2s` buffer) plus separate network/`5xx` retries
- Responsive `Ctrl+C` pausing (showing active and wall-clock time since start) and resumable Phase 2 (`chat.get`) hydration
- Deduplicated JSON archive, 7-column message-level CSV, and saved summary report (`tawk_report_<PROPERTY_ID>.txt`) with wall-clock and paused-time metrics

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

Press **`Ctrl + C`** (`Control + C` on macOS) anytime to pause cleanly—re-running the script resumes from the last saved checkpoint and keeps accumulating your total elapsed runtime.

## Output & Checkpoint Files

- `tawk_checkpoint_<PROPERTY_ID>.json` — atomic resume state and cumulative run stats
- `tawk_list_<PROPERTY_ID>.jsonl` — streamed Phase 1 (`chat.list`) cache
- `tawk_full_<PROPERTY_ID>.jsonl` — streamed Phase 2 (`chat.get`) cache (when enabled)
- `tawk_chats_<PROPERTY_ID>.json` — final deduplicated JSON archive
- `tawk_chats_<PROPERTY_ID>.csv` — flattened 7-column message-level CSV
- `tawk_report_<PROPERTY_ID>.txt` — end-of-run summary report

## Changelog

See [CHANGELOG.md](./CHANGELOG.md) for the full version history.