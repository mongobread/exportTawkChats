# Usage Guide (macOS & Windows PowerShell)

## Prerequisites

- Python 3.10+
- `requests` (`python -m pip install requests`)
- Optional: `python-docx` (`python -m pip install python-docx`) if generating `.docx` Word documents via `--doc docx` or `--doc all`
- A tawk.to REST API key (**Profile → Edit Profile → Rest API Keys**) belonging to a user with member access to your target `PROPERTY_ID`

## Configuration via `.env`, Environment Variables & CLI Flags

Precedence from lowest to highest:
1. Built-in defaults
2. `.env` file (`./.env`, script-directory `.env`, or `--env-file <path>`) — does not overwrite existing non-empty shell variables unless `--env-override` is passed
3. Shell environment variables (`TAWK_API_KEY`, `PROP_ID`, etc.)
4. CLI flags (`--prop-id`, `--source`, `--email`, `--doc`, etc.)

| Flag / Option | Env Variable Fallback | Default | Description |
|---|---|---|---|
| `--env-file` | — | Auto (`./.env` or script `.env`) | Path to a `.env` file to load at startup |
| `--env-override` | — | `False` | Overwrite existing shell environment variables with values from the `.env` file |
| `-p`, `--prop-id` | `PROP_ID` or `TAWK_PROPERTY_ID` | *(required)* | Target 24-character tawk.to Property ID |
| `--source` | `TAWK_SOURCE` | `chats` | Source to export: `chats`, `tickets`, or `both` |
| `--email`, `--search` | `TARGET_EMAIL` | *(none)* | Case-insensitive deep filter across all fields in each chat/ticket |
| `--doc` | `DOC_FORMAT` | `none` | Readable transcript format: `html`, `md`, `docx`, `all`, or `none` |
| `-s`, `--start` | `EXPORT_START` | Auto-inferred from `PROP_ID` (fallback `2025-01-01`) | UTC start date (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`) |
| `-e`, `--end` | `EXPORT_END` | Current UTC time | Optional UTC end date (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`) |
| `-o`, `--output-root` | `EXPORT_DIR` | `exported` | Root directory for per-property `tawk-export-<PROP_ID>/` folders |
| `--fetch-detail`, `--fetch-chat-get` | `FETCH_DETAIL` / `FETCH_VIA_CHAT_GET` (`1`/`true`/`yes`) | `False` | Hydrate each record via `chat.get` / `ticket.get` when list responses omit messages |
| `--reformat-only` | `REFORMAT_ONLY` (`1`/`true`/`yes`) | `False` | Offline mode: filter and regenerate CSV/docs from local `.jsonl`/`.json` (0 API calls) |

## Running on macOS (Zsh)

```zsh
source .venv/bin/activate
cp .env.example .env

# Run using credentials and defaults configured in .env
caffeinate -i python exportTawkChats.py

# Use a specific env file and allow it to override shell variables
caffeinate -i python exportTawkChats.py --env-file .env.staging --env-override

# Export tickets matching an email address and generate a styled HTML report
caffeinate -i python exportTawkChats.py --source tickets --email support@example.com --doc html

# Offline re-filter: search cached tickets for a different keyword with 0 API calls
python exportTawkChats.py --source tickets --search "refund" --doc html --reformat-only
```

## Running on Windows (PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
Copy-Item .env.example .env

# Run using credentials and defaults configured in .env
python exportTawkChats.py

# Use a specific env file and allow it to override shell variables
python exportTawkChats.py --env-file .env.staging --env-override

# Export tickets matching an email address and generate a styled HTML report
python exportTawkChats.py --source tickets --email support@example.com --doc html

# Offline re-filter: search cached tickets for a different keyword with 0 API calls
python exportTawkChats.py --source tickets --search "refund" --doc html --reformat-only
```

## Pausing, Resuming & Output Files

- **Pause anytime:** Press **`Ctrl + C`** (`Control + C` on macOS). Completed windows and cumulative runtime commit atomically to disk before exiting.
- **Resume:** Re-run the same command; chats and tickets maintain independent checkpoints inside `exported/tawk-export-<PROP_ID>/`.
- **Generated files inside `exported/tawk-export-<PROP_ID>/`:**
  - `tawk_checkpoint_<PROP_ID>.json` / `tawk_tickets_checkpoint_<PROP_ID>.json` — atomic resume state per source
  - `tawk_list_<PROP_ID>.jsonl` / `tawk_tickets_list_<PROP_ID>.jsonl` — unfiltered streamed list caches
  - `tawk_full_<PROP_ID>.jsonl` / `tawk_tickets_full_<PROP_ID>.jsonl` — hydrated detail caches (when `--fetch-detail` is used)
  - `tawk_<source>_<PROP_ID>[-filter-<slug>]-<UTC_TS>.csv` — UTF-8 BOM CSV (21-column for chats, 19-column for tickets)
  - `tawk_<source>_<PROP_ID>[-filter-<slug>]-<UTC_TS>.json` — chronologically sorted JSON archive
  - `tawk_<source>_<PROP_ID>[-filter-<slug>]-<UTC_TS>.{html,md,docx}` — optional readable transcript documents
  - `tawk_<source>_<PROP_ID>[-filter-<slug>]-<UTC_TS>_report.txt` — end-of-run summary report

## Troubleshooting

- **`401 Unauthorized`:** `TAWK_API_KEY` in `.env` or your environment is missing, mistyped, or revoked. Repeated failed auth attempts trigger a temporary IP block from tawk.to that clears after ~15 minutes.
- **`403 Forbidden`:** Your API key is valid, but the authenticated tawk.to account does not have member permissions on the specified `PROP_ID`.
- **0 message events in CSV/docs:** Re-run with `--fetch-detail`. Phase 1 stays cached on disk and will be skipped.
- **`.docx` skipped:** Install `python-docx` inside your active virtual environment (`python -m pip install python-docx`), or use `--doc html` / `--doc md` (zero extra dependencies).