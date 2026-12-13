# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.0] - 2026-12-13

### Added
- DevOps-parity 21-column, 1-row-per-chat UTF-8 BOM (`utf-8-sig`) CSV formatter (`build_devops_row`) with chronological inline transcripts covering messages, page navigations (`[navigated to]`), join/leave/rating events, and attachments (`[attachment]`).
- UTC-timestamped output filenames (`tawk_chats_<PROPERTY_ID>-YYYY-MM-DDTHH-MM-SS-mmmZ.csv`, `.json`, and `_report.txt`) to prevent overwriting prior exports.
- Offline `--reformat-only` mode to regenerate the 21-column CSV from existing local `.jsonl` or `.json` archives with 0 API calls.
- Added `tawk_chats_*_report.txt` to `.gitignore`.

### Changed
- **BREAKING:** Replaced the legacy 7-column, 1-row-per-message CSV layout with the 21-column, 1-row-per-chat schema (`id`, `createdOn`, `updatedOn`, `status`, `deleted`, `offlineForm`, `visitorName`, `visitorEmail`, `visitorId`, `personId`, `countryCode`, `city`, `domain`, `ip`, `messageCount`, `chatDuration`, `rating`, `agentIds`, `agentNames`, `tags`, `transcript`).
- Sorted exported JSON and CSV records chronologically by `createdOn` (falling back to first message timestamp).

## [0.7.0] - 2026-12-13

### Added
- Command-line argument parsing (`argparse`) with environment-variable fallbacks: `-p/--prop-id` (`PROP_ID` / `TAWK_PROPERTY_ID`), `-s/--start` (`EXPORT_START`), `-e/--end` (`EXPORT_END`), and `--fetch-chat-get` (`FETCH_VIA_CHAT_GET`).
- Automatic UTC start-date inference (`infer_start_from_prop_id`) from the leading 8-character Unix timestamp of 24-character hex Property IDs (with a 1-day buffer).
- Explicit HTTP `403 Forbidden` handling (`PermissionError`) with property-access diagnostics.
- Cross-platform macOS Zsh and Windows PowerShell usage documentation in `docs/usage.md`.

### Changed
- Removed hardcoded `PROPERTY_ID` and `EXPORT_START` constants from the script body in favor of `configure()` runtime initialization.

## [0.6.0] - 2026-12-13

### Added
- Dynamic session-pace `ETA` estimator (`make_eta_fn`) displayed inside the single-line `ProgressBar` during Phase 1 (`chat.list`) and Phase 2 (`chat.get`).
- Wall-clock start-to-finish duration and time paused between runs in `tawk_report_<PROPERTY_ID>.txt` and `Ctrl+C` pause output.

### Changed
- Clarified `Average Speed` in `tawk_report_<PROPERTY_ID>.txt` as `chats/min (active time)` alongside the `Active Script Time` vs. `Paused Between Runs` breakdown.

## [0.5.0] - 2026-12-13

### Added
- Cross-session cumulative active runtime tracking using `time.monotonic()`, committed to the checkpoint on every save and clean `Ctrl+C` pause.
- Live running elapsed clock (`HH:MM:SS`) displayed alongside the terminal progress bar, continuing to tick during `429` pauses.
- Persistent checkpoint telemetry (`sessions`, `api_calls`, `splits`, `rate_limit_hits`, `rate_limit_wait_seconds`) with automatic schema upgrades for existing `v0.3.0`/`v0.4.0` checkpoints.
- End-of-run summary report printed to the terminal and saved to `tawk_report_<PROPERTY_ID>.txt` (timestamps, active vs. rate-limit wait breakdown, average speed, totals, and file sizes).
- Added `tawk_report_*.txt` to `.gitignore`.

## [0.4.0] - 2026-12-11

### Added
- Zero-dependency single-line terminal `ProgressBar` with automatic Unicode/ASCII character detection (`█░` / `#-`) and terminal width clamping.
- Accurate timeline completion percentage (`calc_date_progress`) accounting for pending bisected sub-windows during both Phase 1 (`chat.list`) and Phase 2 (`chat.get`).
- Live per-second countdown display inside the status bar during HTTP `429` rate-limit pauses and retry backoffs.

### Changed
- Replaced per-slice console prints with in-place progress bar updates while keeping warnings and diagnostics printed cleanly above the bar (`ProgressBar.log`).

## [0.3.0] - 2026-12-11

### Added
- Crash- and sleep-safe atomic checkpointing (`tawk_checkpoint_<PROPERTY_ID>.json` via temporary file swap with Windows `PermissionError` retry).
- Incremental JSONL persistence (`tawk_list_<PROPERTY_ID>.jsonl` and `tawk_full_<PROPERTY_ID>.jsonl`) so completed slices are written to disk immediately and deduplicated on resume.
- Dynamic adaptive window sizing (`START_CHUNK_HOURS=72`, `MIN_CHUNK_HOURS=6`, `MAX_CHUNK_HOURS=336`), shrinking on busy periods and expanding during quiet windows (`<= 15` chats).
- Separate retry handling for transient network errors and HTTP `5xx` responses.
- 1-second sliced `interruptible_sleep` for responsive `Ctrl+C` pausing and local clock resume-time logging during `429` waits.
- Early `[Check] chat.list includes message text? YES/NO` diagnostic on the first non-empty batch and resumable Phase 2 (`chat.get`) hydration.
- Friendly startup error message when `TAWK_API_KEY` is missing.

### Changed
- Removed the `max_retries = 6` failure cap on HTTP `429` responses and added a `+2s` safety buffer to `Retry-After` waits.

### Fixed
- Stopped splitting windows when `total == 50`; splitting now triggers strictly when `total > 50` (avoiding wasted API calls).

## [0.2.0] - 2026-12-11

### Changed
- Adjusted default `EXPORT_START` from `2025-01-01` to `2025-02-01` UTC to match property chat history.
- Increased `INITIAL_CHUNK` from `7` days to `30` days to reduce API requests across low-volume periods.

## [0.1.0] - 2026-12-09

### Added
- Initial Python bulk exporter (`exportTawkChats.py`) for tawk.to REST API v1 (`chat.list`, optional `chat.get`, and `agent.me` auth pre-check via HTTP Basic Auth).
- Recursive date-window bisection down to 1 second to work around the 50-chat `chat.list` response cap and lack of cursor pagination.
- Basic HTTP `429` `Retry-After` handling with exponential backoff fallback (`max_retries=6`).
- In-memory chat deduplication by `id`, writing a raw JSON archive (`tawk_chats_<PROPERTY_ID>.json`) and a flattened 7-column, 1-row-per-message CSV (`tawk_chats_<PROPERTY_ID>.csv`).