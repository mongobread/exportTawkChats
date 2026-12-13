# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.0] - 2026-12-13

### Added
- Per-property output folder organization (`exported/tawk-export-<PROP_ID>/`) for checkpoints, `.jsonl` caches, `.csv`, `.json`, and `_report.txt` outputs.
- `-o` / `--output-root` CLI option and `EXPORT_DIR` environment variable fallback (defaulting to `exported`).
- Added `exported/` to `.gitignore` to keep local export artifacts out of version control.

### Changed
- Updated `load_local_chats` to look inside `exported/tawk-export-<PROP_ID>/` first while retaining fallback lookup for legacy root-level archives.

## [1.0.0] - 2026-12-13

### Added
- DevOps-parity 21-column, 1-row-per-chat UTF-8 BOM (`utf-8-sig`) CSV formatter (`build_devops_row`) with chronological inline transcripts covering messages, page navigations (`[navigated to]`), join/leave/rating events, and attachments (`[attachment]`).
- UTC-timestamped output filenames (`tawk_chats_<PROPERTY_ID>-YYYY-MM-DDTHH-MM-SS-mmmZ.csv`, `.json`, and `_report.txt`) to prevent overwriting prior exports.
- Offline `--reformat-only` mode to regenerate the 21-column CSV from existing local `.jsonl` or `.json` archives with 0 API calls.
- Added `tawk_chats_*_report.txt` to `.gitignore`.

### Changed
- **BREAKING:** Replaced the legacy 7-column, 1-row-per-message CSV layout with the 21-column, 1-row-per-chat schema (`id`, `createdOn`, `updatedOn`, `status`, `deleted`, `offlineForm`, `visitorName`, `visitorEmail`, `visitorId`, `personId`, `countryCode`, `city`, `domain`, `ip`, `messageCount`, `chatDuration`, `rating`, `agentIds`, `agentNames`, `tags`, `transcript`).
- Sorted exported JSON and CSV records chronologically by `createdOn` (falling back to first message timestamp).