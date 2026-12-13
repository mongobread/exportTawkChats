# exportTawkChats

A production-ready, resumable Python bulk exporter for the tawk.to REST API v1 (`chat.list` / `chat.get`). Because `chat.list` caps responses at 50 chats without cursor pagination, the script scans a date range using adaptive windows, tracks live progress, elapsed time, and ETA, saves progress atomically to disk, and exports DevOps-parity 21-column CSVs alongside full JSON archives.

## Features (v1.1.0)

- **Per-property export folders:** Stores checkpoints, `.jsonl` caches, CSVs, JSONs, and reports under `exported/tawk-export-<PROP_ID>/` (configurable via `-o` / `--output-root` or `EXPORT_DIR`)
- **DevOps-parity 21-column CSV (1 row per chat):** UTF-8 BOM (`utf-8-sig`) spreadsheet output with chronological inline transcripts (messages, page navigations, join/leave/rating events, and attachments)
- **UTC-timestamped outputs:** Non-destructive `tawk_chats_<PROP_ID>-YYYY-MM-DDTHH-MM-SS-mmmZ.{csv,json,_report.txt}` filenames
- **Offline regeneration (`--reformat-only`):** Rebuild CSVs directly from local `.jsonl` or `.json` archives with 0 API calls
- **CLI flags with env fallbacks:** `--prop-id`, `--start`, `--end`, `--output-root`, `--fetch-chat-get`, and `--reformat-only`, plus automatic UTC start-date inference from 24-character hex Property IDs
- **Resumable & rate-limit safe:** Atomic checkpoints, incremental `.jsonl` streaming, adaptive windows (`6h`–`336h`), uncapped `429` `Retry-After` backoff, and `403 Forbidden` diagnostics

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

See [docs/usage.md](docs/usage.md) for full CLI flags, custom output directories, offline reformatting, checkpoint resume details, and troubleshooting.

## Changelog

See [CHANGELOG.md](./CHANGELOG.md) for the full version history.