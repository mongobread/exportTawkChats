# exportTawkChats

A resumable Python bulk exporter for the tawk.to REST API v1 (`chat.list` / `chat.get`). Because `chat.list` caps responses at 50 chats without cursor pagination, the script scans a date range using adaptive windows, tracks live progress, elapsed time, and ETA, saves progress to disk after every slice, and outputs an end-of-run summary report.

## Features (v0.7.0)

- CLI flags (`--prop-id`, `--start`, `--end`, `--fetch-chat-get`) with environment-variable fallbacks—no code edits required between properties
- Automatic UTC start-date inference from 24-character hex Property IDs (with 1-day buffer)
- Pre-flight credential check via `agent.me` and clear `403 Forbidden` property-access diagnostics
- Live single-line terminal progress bar with completion percentage, cumulative elapsed clock (`HH:MM:SS`), session-pace `ETA`, and per-second `429` countdown
- Crash-safe atomic checkpoints (`tawk_checkpoint_<PROPERTY_ID>.json`) and incremental `.jsonl` streaming with adaptive window sizing (`6h`–`336h`)
- Deduplicated JSON archive, 7-column message-level CSV, and saved summary report (`tawk_report_<PROPERTY_ID>.txt`)

## Quick Start

**macOS / Linux (Zsh / Bash):**
```zsh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests

export TAWK_API_KEY="YOUR_API_KEY"
caffeinate -i python exportTawkChats.py --prop-id YOUR_PROPERTY_ID
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install requests

$env:TAWK_API_KEY = "YOUR_API_KEY"
python exportTawkChats.py --prop-id YOUR_PROPERTY_ID
```

See [docs/usage.md](docs/usage.md) for full CLI flags, date-range filtering, checkpoint resume instructions, and troubleshooting.

## Changelog

See [CHANGELOG.md](./CHANGELOG.md) for the full version history.