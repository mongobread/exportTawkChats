# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.0] - 2026-12-13

### Added
- Built-in zero-dependency `.env` loader (`load_dotenv_file` and `init_dotenv`) that checks `./.env` and the script directory automatically, supporting `KEY=VALUE`, optional `export ` prefixes, single/double quotes, and `#` comments.
- `--env-file` and `--env-override` CLI options via a two-pass `argparse` pre-parser so custom `.env` paths and override behavior resolve before default argument values.
- Added `.env.example` template and ignored `.env` / `.env.*` (except `!.env.example`) in `.gitignore`.

## [1.2.0] - 2026-12-13

### Added
- Multi-source export support via `--source chats|tickets|both` (`TAWK_SOURCE`), adding resumable `ticket.list` / `ticket.get` scanning with dedicated ticket checkpoints (`tawk_tickets_checkpoint_<PROP_ID>.json`) and a 19-column ticket CSV schema.
- Case-insensitive deep filtering via `--email` / `--search` (`TARGET_EMAIL`) across all string fields in cached chats and tickets, appending a sanitized `-filter-<slug>` suffix to filtered outputs while leaving full `.jsonl` caches intact for offline re-slicing.
- Readable transcript document generation via `--doc html|md|docx|all|none` (`DOC_FORMAT`): styled print-ready HTML with `<mark>` match highlighting, Markdown transcripts, and optional Word `.docx` export via `python-docx`.
- `--fetch-detail` alias for `--fetch-chat-get` (`FETCH_DETAIL`) to hydrate either `chat.get` or `ticket.get`, plus `REFORMAT_ONLY` env var fallback.

### Changed
- Expanded end-of-run export reports to display source type, filter query, cached vs. exported record counts, and generated readable document paths/sizes.

## [1.1.0] - 2026-12-13

### Added
- Per-property output folder organization (`exported/tawk-export-<PROP_ID>/`) for checkpoints, `.jsonl` caches, `.csv`, `.json`, and `_report.txt` outputs.
- `-o` / `--output-root` CLI option and `EXPORT_DIR` environment variable fallback (defaulting to `exported`).
- Added `exported/` to `.gitignore` to keep local export artifacts out of version control.

### Changed
- Updated `load_local_chats` to look inside `exported/tawk-export-<PROP_ID>/` first while retaining fallback lookup for legacy root-level archives.