# exportTawkChats

A production-ready, resumable Python bulk exporter for the tawk.to REST API v1 (`chat.list`/`chat.get` and `ticket.list`/`ticket.get`). Because list endpoints cap responses at 50 records without cursor pagination, the script scans date ranges with adaptive windows, tracks live progress, elapsed time, and ETA, saves checkpoints atomically per property, supports deep email/keyword filtering, and exports CSV, JSON, and readable HTML/Markdown/Word documents.

## Features (v1.3.0)

- **Built-in `.env` support:** Automatically loads `./.env` (or script-directory `.env`) with zero third-party dependencies, plus `--env-file` and `--env-override`
- **Chats, tickets, or both (`--source`):** Resumable adaptive scanning for `chat.list`/`chat.get` (DevOps-parity 21-column CSV) and `ticket.list`/`ticket.get` (19-column ticket CSV)
- **Deep filtering (`--email` / `--search`):** Case-insensitive substring matching across metadata, subjects, and message threads while keeping the full unfiltered `.jsonl` cache on disk for offline re-filtering
- **Readable documents (`--doc`):** Print-friendly standalone `.html` (with match highlighting), `.md` transcripts, and optional `.docx` Word documents (`python-docx`)
- **Per-property export folders:** Organizes all checkpoints, caches, CSVs, JSONs, docs, and reports under `exported/tawk-export-<PROP_ID>/` (configurable via `-o` / `--output-root` or `EXPORT_DIR`)
- **Offline regeneration (`--reformat-only`):** Filter and rebuild CSVs or readable docs from local `.jsonl` caches with 0 API calls
- **Resumable & rate-limit safe:** Atomic checkpoints, incremental `.jsonl` streaming, adaptive windows (`6h`–`336h`), uncapped `429` `Retry-After` backoff, and `403 Forbidden` diagnostics

## Quick Start

**macOS / Linux (Zsh / Bash):**
```zsh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests

cp .env.example .env
# Edit .env to set TAWK_API_KEY and PROP_ID, then run:
caffeinate -i python exportTawkChats.py
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install requests

Copy-Item .env.example .env
# Edit .env to set TAWK_API_KEY and PROP_ID, then run:
python exportTawkChats.py
```

See [docs/usage.md](docs/usage.md) for `.env` override rules, CLI flags, ticket exports, `--email` filtering, `--doc` readable document generation, offline re-slicing, and troubleshooting.

## Changelog

See [CHANGELOG.md](./CHANGELOG.md) for the full version history.