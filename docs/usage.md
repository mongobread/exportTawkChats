# Usage Guide (macOS & Windows PowerShell)

## Prerequisites

- Python 3.10+
- `requests` (`python -m pip install requests`)
- A tawk.to REST API key (**Profile → Edit Profile → Rest API Keys**) belonging to a user with member access to your target `PROPERTY_ID`

## CLI Options & Environment Variables

CLI flags always take precedence over environment variables.

| Flag | Env Variable Fallback | Default | Description |
|---|---|---|---|
| `-p`, `--prop-id` | `PROP_ID` or `TAWK_PROPERTY_ID` | *(required)* | Target 24-character tawk.to Property ID |
| `-s`, `--start` | `EXPORT_START` | Auto-inferred from `PROP_ID` (fallback `2025-01-01`) | UTC start date (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`) |
| `-e`, `--end` | `EXPORT_END` | Current UTC time | Optional UTC end date (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`) |
| `-o`, `--output-root` | `EXPORT_DIR` | `exported` | Root directory for per-property `tawk-export-<PROP_ID>/` folders |
| `--fetch-chat-get` | `FETCH_VIA_CHAT_GET` (`1`/`true`/`yes`) | `False` | Also call `chat.get` per chat when `chat.list` omits message arrays |
| `--reformat-only` | — | `False` | Offline mode: rebuild timestamped 21-column CSV from local `.jsonl`/`.json` (0 API calls, no API key needed) |

## Running on macOS (Zsh)

Activate your virtual environment, set your credentials once for the terminal session, and wrap long runs in `caffeinate -i` so macOS does not sleep mid-export:

```zsh
source .venv/bin/activate
export TAWK_API_KEY="YOUR_API_KEY"
export PROP_ID="YOUR_PROPERTY_ID"

# Full export (writes to exported/tawk-export-<PROP_ID>/)
caffeinate -i python exportTawkChats.py

# Custom output root and UTC date range
caffeinate -i python exportTawkChats.py -o /Volumes/Archive/tawk --start 2025-06-01 --end 2025-12-31

# Regenerate 21-column CSV offline from existing local JSONL/JSON (0 API calls)
python exportTawkChats.py --prop-id YOUR_PROPERTY_ID --reformat-only
```

## Running on Windows (PowerShell)

Activate your virtual environment and set session environment variables with `$env:` (separated by `;` if placed on one line):

```powershell
.\.venv\Scripts\Activate.ps1
$env:TAWK_API_KEY = "YOUR_API_KEY"; $env:PROP_ID = "YOUR_PROPERTY_ID"

# Full export (writes to exported\tawk-export-<PROP_ID>\)
python exportTawkChats.py

# Custom output root and UTC date range
python exportTawkChats.py -o D:\Exports\tawk --start 2025-06-01 --end 2025-12-31

# Regenerate 21-column CSV offline from existing local JSONL/JSON (0 API calls)
python exportTawkChats.py --prop-id YOUR_PROPERTY_ID --reformat-only
```

## Pausing, Resuming & Output Files

- **Pause anytime:** Press **`Ctrl + C`** (`Control + C` on macOS). Completed windows and cumulative runtime commit atomically to disk before exiting.
- **Resume:** Re-run the exact same command; already-scanned slices and `.jsonl` records are skipped automatically.
- **Generated files inside `exported/tawk-export-<PROP_ID>/`:**
  - `tawk_checkpoint_<PROP_ID>.json` — atomic resume state and cumulative telemetry
  - `tawk_list_<PROP_ID>.jsonl` — streamed Phase 1 (`chat.list`) cache
  - `tawk_full_<PROP_ID>.jsonl` — streamed Phase 2 (`chat.get`) cache (when `--fetch-chat-get` is used)
  - `tawk_chats_<PROP_ID>-<UTC_TS>.csv` — 21-column UTF-8 BOM CSV (1 row per chat with inline transcript)
  - `tawk_chats_<PROP_ID>-<UTC_TS>.json` — chronologically sorted raw JSON archive
  - `tawk_chats_<PROP_ID>-<UTC_TS>_report.txt` — end-of-run summary report

## Troubleshooting

- **`401 Unauthorized`:** `TAWK_API_KEY` is missing, mistyped, or revoked. Repeated failed auth attempts trigger a temporary IP block from tawk.to that clears after ~15 minutes.
- **`403 Forbidden`:** Your API key is valid, but the authenticated tawk.to account does not have member permissions on the specified `PROP_ID`.
- **CSV has 0 transcript events:** Re-run with `--fetch-chat-get`. Phase 1 (`tawk_list_<PROP_ID>.jsonl`) stays cached on disk and will not be re-fetched.