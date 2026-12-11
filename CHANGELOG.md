# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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