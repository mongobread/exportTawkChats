import argparse
import csv
import json
import math
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
import requests

BASE_URL = "https://api.tawk.to/v1"

# Adaptive chunk bounds (hours): expands in quiet months, shrinks in busy months
START_CHUNK_HOURS = 72     # 3 days initially
MIN_CHUNK_HOURS = 6        # 6 hours during heavy traffic
MAX_CHUNK_HOURS = 336      # 14 days during quiet traffic

CHAT_GET_ID_FIELD = "chatId"

DEVOPS_COLUMNS = [
    "id",
    "createdOn",
    "updatedOn",
    "status",
    "deleted",
    "offlineForm",
    "visitorName",
    "visitorEmail",
    "visitorId",
    "personId",
    "countryCode",
    "city",
    "domain",
    "ip",
    "messageCount",
    "chatDuration",
    "rating",
    "agentIds",
    "agentNames",
    "tags",
    "transcript",
]

# Runtime globals initialized in configure()
PROPERTY_ID: str = ""
EXPORT_START: datetime = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
EXPORT_END_OVERRIDE: datetime | None = None
FETCH_VIA_CHAT_GET: bool = False
REFORMAT_ONLY: bool = False

OUTPUT_ROOT: Path = Path("exported")
PROP_DIR: Path = Path("exported/tawk-export-default")
STATE_FILE: Path = Path("exported/tawk-export-default/tawk_checkpoint.json")
LIST_JSONL: Path = Path("exported/tawk-export-default/tawk_list.jsonl")
FULL_JSONL: Path = Path("exported/tawk-export-default/tawk_full.jsonl")

session = requests.Session()
session.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json",
})

active_state: dict | None = None
last_flushed_mono: float = time.monotonic()


def script_name() -> str:
    return Path(sys.argv[0]).name or "exportTawkChats.py"


def file_timestamp_utc(dt: datetime | None = None) -> str:
    """UTC filename timestamp: YYYY-MM-DDTHH-MM-SS-mmmZ."""
    dt = (dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ms = dt.microsecond // 1000
    return dt.strftime("%Y-%m-%dT%H-%M-%S") + f"-{ms:03d}Z"


def make_output_stem(prop_id: str, dt: datetime | None = None) -> Path:
    return PROP_DIR / f"tawk_chats_{prop_id}-{file_timestamp_utc(dt)}"


def format_duration(seconds: float) -> str:
    """Format seconds as HH:MM:SS (or Xd HH:MM:SS if >= 24h)."""
    total_sec = max(0, int(round(seconds)))
    days, rem = divmod(total_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{mins:02d}:{secs:02d}"
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def format_size(num_bytes: int) -> str:
    """Format byte count into a human-readable size."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} GB"


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_user_date(value: str) -> datetime:
    """Parse YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ as UTC datetime."""
    cleaned = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{value}'. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ.")


def infer_start_from_prop_id(prop_id: str) -> datetime | None:
    """Extract creation date from a 24-char hex ObjectId (minus 1-day buffer)."""
    if len(prop_id) != 24:
        return None
    try:
        ts = int(prop_id[:8], 16)
    except ValueError:
        return None
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    if datetime(2012, 1, 1, tzinfo=timezone.utc) <= dt <= datetime.now(timezone.utc) + timedelta(days=1):
        return (dt - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return None


def format_local_and_utc(utc_iso: str) -> str:
    dt_local = parse_iso(utc_iso).astimezone()
    tz_name = dt_local.strftime("%Z").strip()
    local_str = dt_local.strftime("%Y-%m-%d %I:%M:%S %p")
    if tz_name:
        local_str = f"{local_str} {tz_name}"
    return f"{local_str} (UTC: {utc_iso})"


def flush_elapsed(state: dict) -> None:
    """Commit elapsed monotonic time since last flush into checkpoint stats."""
    global last_flushed_mono
    now_mono = time.monotonic()
    delta = max(0.0, now_mono - last_flushed_mono)
    last_flushed_mono = now_mono
    state["stats"]["elapsed_seconds"] = float(state["stats"].get("elapsed_seconds", 0.0)) + delta


def get_total_elapsed(state: dict) -> float:
    """Return live cumulative active runtime across all sessions."""
    saved = float(state["stats"].get("elapsed_seconds", 0.0))
    unsaved = max(0.0, time.monotonic() - last_flushed_mono)
    return saved + unsaved


def make_eta_fn(start_pct: float, start_mono: float, get_pct_fn):
    """Estimate remaining time based on current session's real progress pace."""
    def _eta() -> str:
        cur_pct = get_pct_fn()
        if cur_pct >= 100.0:
            return "ETA 00:00:00"
        delta_pct = cur_pct - start_pct
        elapsed = time.monotonic() - start_mono
        if delta_pct < 0.05 or elapsed < 5.0:
            return "ETA --:--:--"
        remaining_sec = ((100.0 - cur_pct) / delta_pct) * elapsed
        return f"ETA ~{format_duration(remaining_sec)}"
    return _eta


class ProgressBar:
    """Zero-dependency single-line terminal progress bar with elapsed clock and ETA."""

    def __init__(self, bar_width: int = 16) -> None:
        self.bar_width = bar_width
        self.active = False
        self.pct = 0.0
        self.meta = ""
        self.status = ""
        self.elapsed_fn = None
        self.eta_fn = None
        self._last_len = 0
        self.fill_char, self.empty_char = self._pick_chars()

    @staticmethod
    def _pick_chars() -> tuple[str, str]:
        enc = sys.stdout.encoding or "utf-8"
        try:
            "█░".encode(enc)
            return "█", "░"
        except (UnicodeEncodeError, LookupError):
            return "#", "-"

    def update(self, pct: float | None = None, meta: str | None = None, status: str | None = None) -> None:
        if pct is not None:
            self.pct = max(0.0, min(100.0, pct))
        if meta is not None:
            self.meta = meta
        if status is not None:
            self.status = status
        self.active = True
        self._draw()

    def _draw(self) -> None:
        filled = int(round(self.bar_width * (self.pct / 100.0)))
        bar = (self.fill_char * filled) + (self.empty_char * (self.bar_width - filled))
        parts = [f"[{bar}] {self.pct:5.1f}%"]
        if self.elapsed_fn is not None:
            parts.append(format_duration(self.elapsed_fn()))
        if self.eta_fn is not None:
            eta_str = self.eta_fn()
            if eta_str:
                parts.append(eta_str)
        if self.meta:
            parts.append(self.meta)
        if self.status:
            parts.append(self.status)
        line = " | ".join(parts)

        cols = shutil.get_terminal_size((120, 24)).columns
        max_len = max(20, cols - 1)
        if len(line) > max_len:
            line = line[: max_len - 1] + "…"

        pad = max(0, self._last_len - len(line))
        sys.stdout.write("\r" + line + (" " * pad))
        sys.stdout.flush()
        self._last_len = len(line)

    def log(self, message: str) -> None:
        """Print a permanent line cleanly above the active progress bar."""
        if self.active and self._last_len:
            sys.stdout.write("\r" + (" " * self._last_len) + "\r")
            self._last_len = 0
        print(message, flush=True)
        if self.active:
            self._draw()

    def finish(self) -> None:
        if self.active:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.active = False
            self._last_len = 0


pbar = ProgressBar()


def configure() -> None:
    """Parse CLI arguments with environment-variable fallbacks."""
    global PROPERTY_ID, EXPORT_START, EXPORT_END_OVERRIDE
    global FETCH_VIA_CHAT_GET, REFORMAT_ONLY
    global OUTPUT_ROOT, PROP_DIR, STATE_FILE, LIST_JSONL, FULL_JSONL

    parser = argparse.ArgumentParser(
        description="Resumable bulk exporter for tawk.to REST API v1 chats (21-column CSV + JSON)."
    )
    parser.add_argument(
        "-p", "--prop-id",
        default=os.environ.get("PROP_ID") or os.environ.get("TAWK_PROPERTY_ID"),
        help="Target tawk.to Property ID (or set PROP_ID env var).",
    )
    parser.add_argument(
        "-s", "--start",
        default=os.environ.get("EXPORT_START"),
        help="Start date in UTC: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ (auto-inferred from PROP_ID if omitted).",
    )
    parser.add_argument(
        "-e", "--end",
        default=os.environ.get("EXPORT_END"),
        help="Optional end date in UTC: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ (defaults to now).",
    )
    parser.add_argument(
        "-o", "--output-root",
        type=Path,
        default=Path(os.environ.get("EXPORT_DIR", "exported")),
        help="Root output directory for per-property export folders (default: exported).",
    )
    parser.add_argument(
        "--fetch-chat-get",
        action="store_true",
        default=os.environ.get("FETCH_VIA_CHAT_GET", "").strip().lower() in ("1", "true", "yes"),
        help="Also call chat.get per chat if chat.list returns empty message arrays.",
    )
    parser.add_argument(
        "--reformat-only",
        action="store_true",
        help="Offline mode: regenerate timestamped 21-column CSV from existing local JSONL/JSON (0 API calls).",
    )
    args = parser.parse_args()

    prop_id = (args.prop_id or "").strip()
    if not prop_id:
        print("ERROR: Property ID is missing.")
        print('  macOS/Zsh :  export PROP_ID="YOUR_PROPERTY_ID"')
        print('  PowerShell:  $env:PROP_ID = "YOUR_PROPERTY_ID"')
        print(f"  CLI flag  :  python {script_name()} --prop-id YOUR_PROPERTY_ID")
        sys.exit(1)

    PROPERTY_ID = prop_id
    FETCH_VIA_CHAT_GET = bool(args.fetch_chat_get)
    REFORMAT_ONLY = bool(args.reformat_only)

    if not REFORMAT_ONLY:
        api_key = os.environ.get("TAWK_API_KEY", "").strip()
        if not api_key:
            print("ERROR: TAWK_API_KEY is not set in this terminal.")
            print('  macOS/Zsh :  export TAWK_API_KEY="YOUR_API_KEY" PROP_ID="YOUR_PROPERTY_ID"')
            print('  PowerShell:  $env:TAWK_API_KEY = "YOUR_API_KEY"; $env:PROP_ID = "YOUR_PROPERTY_ID"')
            sys.exit(1)
        session.auth = (api_key, "")  # HTTP Basic Auth: API key as username, blank password

    if args.start:
        EXPORT_START = parse_user_date(args.start)
    else:
        inferred = infer_start_from_prop_id(PROPERTY_ID)
        if inferred is not None:
            EXPORT_START = inferred
            if not REFORMAT_ONLY:
                print(f"Auto-detected property start date from PROP_ID: {iso(EXPORT_START)} (override with --start)")
        else:
            EXPORT_START = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    if args.end:
        EXPORT_END_OVERRIDE = parse_user_date(args.end)

    OUTPUT_ROOT = args.output_root
    PROP_DIR = OUTPUT_ROOT / f"tawk-export-{PROPERTY_ID}"
    PROP_DIR.mkdir(parents=True, exist_ok=True)

    STATE_FILE = PROP_DIR / f"tawk_checkpoint_{PROPERTY_ID}.json"
    LIST_JSONL = PROP_DIR / f"tawk_list_{PROPERTY_ID}.jsonl"
    FULL_JSONL = PROP_DIR / f"tawk_full_{PROPERTY_ID}.jsonl"


def calc_date_progress(state: dict) -> tuple[float, str]:
    export_start = parse_iso(state["export_start"])
    export_end = parse_iso(state["export_end"])
    total_sec = max(1.0, (export_end - export_start).total_seconds())
    queued_sec = (parse_iso(state["next_start"]) - export_start).total_seconds()
    pending_sec = sum(
        (parse_iso(e) - parse_iso(s)).total_seconds()
        for s, e, _ in state.get("pending_windows", [])
    )
    done_sec = max(0.0, min(total_sec, queued_sec - pending_sec))
    pct = (done_sec / total_sec) * 100.0
    if state.get("pending_windows"):
        cur_date = state["pending_windows"][-1][0][:10]
    else:
        cur_date = state["next_start"][:10]
    return pct, cur_date


def interruptible_sleep(seconds: int, label_prefix: str = "") -> None:
    """Sleep in 1s slices with live elapsed + ETA + countdown and instant Ctrl+C."""
    end_mono = time.monotonic() + max(0, seconds)
    while True:
        remaining = end_mono - time.monotonic()
        if remaining <= 0:
            break
        if label_prefix:
            sec_left = math.ceil(remaining)
            if pbar.active:
                pbar.update(status=f"{label_prefix}{sec_left}s")
            else:
                sys.stdout.write(f"\r{label_prefix}{sec_left}s   ")
                sys.stdout.flush()
        elif pbar.active:
            pbar.update()
        time.sleep(min(1.0, remaining))
    if label_prefix and not pbar.active:
        sys.stdout.write("\n")
        sys.stdout.flush()


def ensure_stats(state: dict) -> dict:
    """Ensure stats dictionary exists (upgrades older checkpoint files cleanly)."""
    stats = state.setdefault("stats", {})
    stats.setdefault("first_started_at", state.get("export_end") or iso(datetime.now(timezone.utc)))
    stats.setdefault("completed_at", None)
    stats.setdefault("elapsed_seconds", 0.0)
    stats.setdefault("sessions", 0)
    stats.setdefault("api_calls", 0)
    stats.setdefault("splits", 0)
    stats.setdefault("rate_limit_hits", 0)
    stats.setdefault("rate_limit_wait_seconds", 0.0)
    return state


def save_state(state: dict) -> None:
    """Atomically write checkpoint state (with elapsed time committed)."""
    flush_elapsed(state)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    data = json.dumps(state, ensure_ascii=False, indent=2)
    tmp.write_text(data, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, STATE_FILE)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.15)


def load_or_init_state() -> dict:
    global active_state, last_flushed_mono
    last_flushed_mono = time.monotonic()

    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        ensure_stats(state)
        state["stats"]["sessions"] += 1
        active_state = state
        save_state(state)
        print(
            f"Resuming from checkpoint: {STATE_FILE} "
            f"(phase={state['phase']} | session #{state['stats']['sessions']} | "
            f"prior active time: {format_duration(state['stats']['elapsed_seconds'])})"
        )
        return state

    now_iso = iso(datetime.now(timezone.utc))
    end_iso = iso(EXPORT_END_OVERRIDE) if EXPORT_END_OVERRIDE else now_iso
    state = {
        "property_id": PROPERTY_ID,
        "export_start": iso(EXPORT_START),
        "export_end": end_iso,
        "next_start": iso(EXPORT_START),
        "chunk_hours": START_CHUNK_HOURS,
        "pending_windows": [],
        "phase": "list",
        "stats": {
            "first_started_at": now_iso,
            "completed_at": None,
            "elapsed_seconds": 0.0,
            "sessions": 1,
            "api_calls": 0,
            "splits": 0,
            "rate_limit_hits": 0,
            "rate_limit_wait_seconds": 0.0,
        },
    }
    active_state = state
    save_state(state)
    print(f"Started new export checkpoint: {STATE_FILE}")
    print(f"Target Property: {PROPERTY_ID} | Range: {state['export_start']} -> {state['export_end']}")
    return state


def load_jsonl_ids(path: Path) -> set:
    ids = set()
    if not path.exists():
        return ids
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                cid = obj.get("id") or obj.get("_id")
                if cid:
                    ids.add(cid)
            except json.JSONDecodeError:
                continue
    return ids


def load_jsonl_records(path: Path) -> list[dict]:
    records = {}
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                cid = obj.get("id") or obj.get("_id")
                if cid:
                    records[cid] = obj
            except json.JSONDecodeError:
                continue
    return list(records.values())


def append_jsonl(path: Path, items: list) -> None:
    if not items:
        return
    with path.open("a", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
        f.flush()


def api_post(method: str, payload: dict, max_net_retries: int = 6) -> dict:
    url = f"{BASE_URL}/{method}"
    net_attempt = 0

    while True:
        if active_state is not None:
            active_state["stats"]["api_calls"] += 1

        try:
            resp = session.post(url, json=payload, timeout=30)
        except requests.RequestException as exc:
            net_attempt += 1
            if net_attempt > max_net_retries:
                raise RuntimeError(f"Network error on {method} after {max_net_retries} retries: {exc}") from exc
            wait_s = min(60, 2 ** net_attempt)
            pbar.log(f"Network hiccup ({exc}). Retrying in {wait_s}s...")
            interruptible_sleep(wait_s, label_prefix="Net retry ")
            continue

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "").strip()
            try:
                wait_s = int(float(retry_after)) + 2
            except ValueError:
                wait_s = 60
            resume_local = (datetime.now() + timedelta(seconds=wait_s)).strftime("%I:%M %p")
            if active_state is not None:
                active_state["stats"]["rate_limit_hits"] += 1
            wait_start = time.monotonic()
            try:
                interruptible_sleep(wait_s, label_prefix=f"429 ({resume_local}) ")
            finally:
                if active_state is not None:
                    active_state["stats"]["rate_limit_wait_seconds"] += max(0.0, time.monotonic() - wait_start)
            continue

        if resp.status_code == 403:
            pbar.finish()
            raise PermissionError(
                f"403 Forbidden on {method} for property '{PROPERTY_ID}'. "
                "Verify that the authenticated tawk.to user is a member with access to this property "
                f"(API response: {resp.text})."
            )

        if resp.status_code >= 500:
            net_attempt += 1
            if net_attempt > max_net_retries:
                resp.raise_for_status()
            wait_s = min(60, 2 ** net_attempt)
            pbar.log(f"Server error ({resp.status_code}). Retrying in {wait_s}s...")
            interruptible_sleep(wait_s, label_prefix="Server retry ")
            continue

        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            raise RuntimeError(f"API error on {method}: {body}")
        return body


def run_list_phase(state: dict) -> None:
    export_end = parse_iso(state["export_end"])
    seen_ids = load_jsonl_ids(LIST_JSONL)
    checked_messages_sample = False

    start_pct, cur_date = calc_date_progress(state)
    pbar.eta_fn = make_eta_fn(start_pct, time.monotonic(), lambda: calc_date_progress(state)[0])

    print(f"Phase 1 (chat.list): {len(seen_ids):,} unique chats already saved on disk.")
    pbar.update(pct=start_pct, meta=f"{cur_date} | {len(seen_ids):,} chats", status="Starting...")

    while True:
        if not state["pending_windows"]:
            next_start = parse_iso(state["next_start"])
            if next_start >= export_end:
                state["phase"] = "list_done"
                save_state(state)
                pbar.eta_fn = None
                pbar.update(pct=100.0, meta=f"{state['export_end'][:10]} | {len(seen_ids):,} chats", status="Done!")
                pbar.finish()
                return

            chunk_hours = state.get("chunk_hours", START_CHUNK_HOURS)
            w_end = min(next_start + timedelta(hours=chunk_hours), export_end)
            state["pending_windows"].append([iso(next_start), iso(w_end), True])
            state["next_start"] = iso(w_end)
            save_state(state)

        start_s, end_s, is_top_level = state["pending_windows"][-1]
        start_dt = parse_iso(start_s)
        end_dt = parse_iso(end_s)

        pct, cur_date = calc_date_progress(state)
        pbar.update(pct=pct, meta=f"{cur_date} | {len(seen_ids):,} chats", status="Fetching...")

        res = api_post("chat.list", {
            "propertyId": PROPERTY_ID,
            "size": 50,
            "startDate": start_s,
            "endDate": end_s,
        })
        chats = res.get("data") or []
        raw_total = res.get("total")
        span_sec = int((end_dt - start_dt).total_seconds())

        needs_split = (raw_total > 50) if isinstance(raw_total, int) else (len(chats) >= 50)
        state["pending_windows"].pop()

        if needs_split and span_sec >= 2:
            mid_dt = start_dt + timedelta(seconds=span_sec // 2)
            mid_s = iso(mid_dt)
            state["pending_windows"].append([mid_s, end_s, False])
            state["pending_windows"].append([start_s, mid_s, False])
            state["chunk_hours"] = max(MIN_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) // 2)
            state["stats"]["splits"] += 1
            save_state(state)
            pbar.update(status=f"Split {start_s[:10]} (total={raw_total})")
            continue

        if needs_split and span_sec < 2:
            pbar.log(f"WARNING: >50 chats inside 1s window {start_s} -> {end_s}; saving returned 50.")

        new_chats = []
        for chat in chats:
            cid = chat.get("id") or chat.get("_id")
            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                new_chats.append(chat)

        append_jsonl(LIST_JSONL, new_chats)

        if not checked_messages_sample and chats:
            checked_messages_sample = True
            has_msgs = any(bool(c.get("messages")) for c in chats)
            pbar.log(f"[Check] chat.list includes message text? {'YES' if has_msgs else 'NO (use --fetch-chat-get)'}")

        total_num = raw_total if isinstance(raw_total, int) else len(chats)
        if is_top_level and total_num <= 15:
            state["chunk_hours"] = min(MAX_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) * 2)

        save_state(state)
        pct, cur_date = calc_date_progress(state)
        pbar.update(
            pct=pct,
            meta=f"{cur_date} | {len(seen_ids):,} chats",
            status=f"+{len(new_chats)} (chunk {state['chunk_hours']}h)",
        )


def run_hydrate_phase(state: dict) -> None:
    listed = load_jsonl_records(LIST_JSONL)
    done_ids = load_jsonl_ids(FULL_JSONL)
    remaining = [c.get("id") or c.get("_id") for c in listed if (c.get("id") or c.get("_id")) not in done_ids]

    total = max(1, len(listed))
    done_count = len(done_ids)
    current_count = [done_count]
    start_pct = (done_count / total) * 100.0
    pbar.eta_fn = make_eta_fn(start_pct, time.monotonic(), lambda: (current_count[0] / total) * 100.0)

    print(f"Phase 2 (chat.get): {done_count:,} hydrated, {len(remaining):,} remaining.")
    pbar.update(pct=start_pct, meta=f"{done_count:,}/{len(listed):,} chats", status="Hydrating...")

    for idx, cid in enumerate(remaining, start=1):
        detail = api_post("chat.get", {"propertyId": PROPERTY_ID, CHAT_GET_ID_FIELD: cid})
        chat_obj = detail.get("data", detail)
        if isinstance(chat_obj, dict) and not (chat_obj.get("id") or chat_obj.get("_id")):
            chat_obj["id"] = cid
        append_jsonl(FULL_JSONL, [chat_obj])
        current_count[0] = done_count + idx
        if idx % 10 == 0 or idx == len(remaining):
            save_state(state)
        pbar.update(
            pct=(current_count[0] / total) * 100.0,
            meta=f"{current_count[0]:,}/{len(listed):,} chats",
            status="Hydrating...",
        )

    pbar.eta_fn = None
    pbar.update(pct=100.0, meta=f"{len(listed):,}/{len(listed):,} chats", status="Done!")
    pbar.finish()


# ---------------------------------------------------------------------------
# DevOps-parity 21-column CSV formatting (1 row per chat)
# ---------------------------------------------------------------------------

def bool_str(val) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if val is None:
        return ""
    return str(val)


def format_attachment_entry(att) -> str:
    if not isinstance(att, dict):
        return f"[attachment] {att}"
    content = att.get("content") if isinstance(att.get("content"), dict) else {}
    file_obj = content.get("file") if isinstance(content.get("file"), dict) else {}
    if not file_obj and isinstance(att.get("file"), dict):
        file_obj = att["file"]
    name = file_obj.get("name") or att.get("name") or att.get("filename") or ""
    url = file_obj.get("url") or att.get("url") or ""
    parts = [str(p).strip() for p in (name, url) if p]
    return "[attachment] " + " ".join(parts) if parts else "[attachment]"


def format_message_body(m: dict) -> str:
    mtype = str(m.get("type") or "").strip().lower()
    msg_text = m.get("msg")
    msg_text = "" if msg_text is None else str(msg_text)
    data = m.get("data") if isinstance(m.get("data"), dict) else {}
    attchs = m.get("attchs") or m.get("attachments") or []

    if mtype == "nav" or (not msg_text and not attchs and ("url" in data or "title" in data)):
        title = str(data.get("title") or m.get("title") or "").strip()
        url = str(data.get("url") or m.get("url") or "").strip()
        nav_str = " ".join(x for x in (title, url) if x)
        return f"[navigated to] {nav_str}".strip()

    if mtype in ("join", "joined", "agent_join"):
        return "[joined the chat]"
    if mtype in ("leave", "left", "agent_leave"):
        return "[left the chat]"
    if mtype in ("rate", "rating"):
        val = data.get("rating", data.get("value", m.get("rating", m.get("value"))))
        return f"[rated the chat {val}]" if val is not None and val != "" else "[rated the chat]"

    parts = []
    if msg_text:
        parts.append(msg_text)

    if isinstance(attchs, list) and attchs:
        for att in attchs:
            parts.append(format_attachment_entry(att))
    elif mtype == "file" and isinstance(m.get("file"), dict):
        parts.append(format_attachment_entry({"file": m["file"]}))

    if parts:
        return "\n".join(parts)

    if mtype:
        return f"[{mtype}]"
    return ""


def build_devops_row(chat: dict) -> tuple[dict, int]:
    """Convert one chat JSON object into a DevOps 21-column CSV row."""
    cid = chat.get("id") or chat.get("_id") or ""
    visitor = chat.get("visitor") if isinstance(chat.get("visitor"), dict) else {}
    location = chat.get("location") if isinstance(chat.get("location"), dict) else {}

    v_name = visitor.get("name") or ""
    v_email = visitor.get("email") or ""
    v_id = visitor.get("id") or ""

    agent_ids: list[str] = []
    agent_names: list[str] = []
    if isinstance(chat.get("agentIds"), list):
        for aid in chat["agentIds"]:
            if aid and str(aid) not in agent_ids:
                agent_ids.append(str(aid))
    if isinstance(chat.get("agentNames"), list):
        for aname in chat["agentNames"]:
            if aname and str(aname) not in agent_names:
                agent_names.append(str(aname))

    raw_messages = chat.get("messages") if isinstance(chat.get("messages"), list) else []
    transcript_lines: list[str] = []
    first_nav_domain = ""
    first_ts = ""
    last_ts = ""

    for m in raw_messages:
        if not isinstance(m, dict):
            continue
        ts = str(m.get("time") or "")
        if ts:
            if not first_ts:
                first_ts = ts
            last_ts = ts

        sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
        stype = str(sender.get("t") or "").strip().lower()
        sname = str(sender.get("n") or "").strip()
        sid = str(sender.get("id") or "").strip()

        if stype == "a":
            if sid and sid not in agent_ids:
                agent_ids.append(sid)
            if sname and sname not in agent_names:
                agent_names.append(sname)
            speaker = f"{sname or 'Agent'} (agent)"
        elif stype == "v":
            speaker = f"{sname or v_name or 'Visitor'} (visitor)"
        elif stype == "s":
            speaker = "System"
        else:
            speaker = sname or stype or "Unknown"

        if not first_nav_domain:
            data = m.get("data") if isinstance(m.get("data"), dict) else {}
            url = data.get("url") or m.get("url") or ""
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                first_nav_domain = urlparse(url).netloc

        body = format_message_body(m)
        prefix = f"[{ts}] {speaker}:" if ts else f"{speaker}:"
        transcript_lines.append(f"{prefix} {body}" if body else prefix)

    tags_raw = chat.get("tags")
    if isinstance(tags_raw, list):
        tags_str = ", ".join(str(t) for t in tags_raw if t is not None and str(t) != "")
    elif tags_raw is None:
        tags_str = ""
    else:
        tags_str = str(tags_raw)

    created_on = chat.get("createdOn") or chat.get("createdAt") or first_ts
    updated_on = chat.get("updatedOn") or chat.get("updatedAt") or last_ts
    domain = chat.get("domain") or first_nav_domain or ""
    msg_count = chat.get("messageCount")
    chat_dur = chat.get("chatDuration")
    rating = chat.get("rating")

    row = {
        "id": cid,
        "createdOn": created_on,
        "updatedOn": updated_on,
        "status": str(chat.get("status") or ""),
        "deleted": bool_str(chat.get("deleted")),
        "offlineForm": bool_str(chat.get("offlineForm")),
        "visitorName": v_name,
        "visitorEmail": v_email,
        "visitorId": v_id,
        "personId": chat.get("personId") or visitor.get("personId") or "",
        "countryCode": (
            location.get("countryCode")
            or location.get("country")
            or visitor.get("countryCode")
            or visitor.get("country")
            or ""
        ),
        "city": location.get("city") or visitor.get("city") or "",
        "domain": domain,
        "ip": chat.get("ip") or visitor.get("ip") or location.get("ip") or "",
        "messageCount": "" if msg_count is None else msg_count,
        "chatDuration": "" if chat_dur is None else chat_dur,
        "rating": "" if rating is None else rating,
        "agentIds": ", ".join(agent_ids),
        "agentNames": ", ".join(agent_names),
        "tags": tags_str,
        "transcript": "\n".join(transcript_lines),
    }
    return row, len(transcript_lines)


def load_local_chats() -> list[dict]:
    primary = FULL_JSONL if (FETCH_VIA_CHAT_GET and FULL_JSONL.exists()) else LIST_JSONL
    if primary.exists():
        return load_jsonl_records(primary)

    candidates = sorted(
        PROP_DIR.glob(f"tawk_chats_{PROPERTY_ID}-*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    legacy_candidates = sorted(
        Path(".").glob(f"tawk_chats_{PROPERTY_ID}-*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    candidates.extend(legacy_candidates)
    legacy_json = Path(f"tawk_chats_{PROPERTY_ID}.json")
    if legacy_json.exists():
        candidates.append(legacy_json)

    for cand in candidates:
        if cand.exists():
            print(f"Loading existing archive: {cand}")
            data = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    return []


def write_final_outputs(all_chats: list[dict], stem: Path, write_json: bool = True) -> tuple[int, int]:
    def sort_key(c: dict) -> str:
        c_on = c.get("createdOn") or c.get("createdAt")
        if c_on:
            return str(c_on)
        msgs = c.get("messages") or []
        if msgs and isinstance(msgs[0], dict):
            return str(msgs[0].get("time") or "")
        return ""

    all_chats = sorted(all_chats, key=sort_key)

    final_json = Path(f"{stem}.json")
    final_csv = Path(f"{stem}.csv")

    if write_json:
        with final_json.open("w", encoding="utf-8") as f:
            json.dump(all_chats, f, ensure_ascii=False, indent=2)

    total_events = 0
    with final_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=DEVOPS_COLUMNS, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()
        for chat in all_chats:
            row, event_count = build_devops_row(chat)
            writer.writerow(row)
            total_events += event_count

    if all_chats and total_events == 0 and not FETCH_VIA_CHAT_GET and not REFORMAT_ONLY:
        print(
            "\nNOTE: chat.list returned 0 messages across all chats. "
            "Re-run with --fetch-chat-get — Phase 1 is already saved and will be skipped!"
        )
    return len(all_chats), total_events


def print_and_save_report(state: dict, chat_count: int, total_events: int, stem: Path, completed_dt: datetime) -> None:
    completed_iso = iso(completed_dt)
    state["stats"]["completed_at"] = completed_iso
    save_state(state)

    stats = state["stats"]
    total_active = float(stats.get("elapsed_seconds", 0.0))
    first_started = stats["first_started_at"]
    raw_wall_clock = (parse_iso(completed_iso) - parse_iso(first_started)).total_seconds()
    total_wall_clock = max(total_active, raw_wall_clock)
    paused_between = max(0.0, total_wall_clock - total_active)

    wait_sec = float(stats.get("rate_limit_wait_seconds", 0.0))
    active_fetch_sec = max(0.0, total_active - wait_sec)
    chats_per_min = (chat_count / (total_active / 60.0)) if total_active > 0 else 0.0

    final_json = Path(f"{stem}.json")
    final_csv = Path(f"{stem}.csv")
    report_txt = Path(f"{stem}_report.txt")

    json_size = format_size(final_json.stat().st_size) if final_json.exists() else "N/A"
    csv_size = format_size(final_csv.stat().st_size) if final_csv.exists() else "N/A"

    lines = [
        "=" * 70,
        "                     TAWK.TO CHAT EXPORT REPORT",
        "=" * 70,
        f"Property ID             : {PROPERTY_ID}",
        f"Export Folder           : {PROP_DIR}",
        f"Date Range Scanned      : {state['export_start']} -> {state['export_end']}",
        f"Export Started          : {format_local_and_utc(first_started)}",
        f"Export Completed        : {format_local_and_utc(completed_iso)}",
        "-" * 70,
        f"Total Time (Start->End) : {format_duration(total_wall_clock)} (wall-clock until complete)",
        f"Active Script Time      : {format_duration(total_active)} (across {stats['sessions']} session(s))",
        f"  - Active Fetching     : {format_duration(active_fetch_sec)}",
        f"  - 429 Rate Waits      : {format_duration(wait_sec)} ({stats['rate_limit_hits']:,} pause(s))",
        f"Paused Between Runs     : {format_duration(paused_between)}",
        f"Average Speed           : {chats_per_min:.1f} chats/min (active time)",
        "-" * 70,
        f"Unique Chats Exported   : {chat_count:,}",
        f"Total Transcript Events : {total_events:,}",
        f"API Calls / Splits      : {stats['api_calls']:,} calls / {stats['splits']:,} splits",
        "-" * 70,
        f"CSV Export (21-col)     : {final_csv.name} ({csv_size})",
        f"JSON Archive            : {final_json.name} ({json_size})",
        f"Report File             : {report_txt.name}",
        "=" * 70,
    ]
    report_text = "\n".join(lines)
    report_txt.write_text(report_text + "\n", encoding="utf-8")
    print("\n" + report_text)


def main() -> None:
    configure()

    if REFORMAT_ONLY:
        all_chats = load_local_chats()
        if not all_chats:
            print(f"ERROR: No local JSONL or JSON archive found for property '{PROPERTY_ID}'.")
            sys.exit(1)
        stem = make_output_stem(PROPERTY_ID, datetime.now(timezone.utc))
        chat_count, total_events = write_final_outputs(all_chats, stem, write_json=False)
        csv_path = Path(f"{stem}.csv")
        print(
            f"Reformatted {chat_count:,} chats ({total_events:,} transcript events) -> "
            f"{csv_path} ({format_size(csv_path.stat().st_size)})"
        )
        return

    me = api_post("agent.me", {})
    print("Authenticated as:", me.get("data"))

    state = load_or_init_state()
    pbar.elapsed_fn = lambda: get_total_elapsed(state)

    if state["phase"] != "list_done":
        run_list_phase(state)

    if FETCH_VIA_CHAT_GET:
        run_hydrate_phase(state)

    all_chats = load_local_chats()
    completed_dt = datetime.now(timezone.utc)
    stem = make_output_stem(PROPERTY_ID, completed_dt)
    chat_count, total_events = write_final_outputs(all_chats, stem, write_json=True)
    print_and_save_report(state, chat_count, total_events, stem, completed_dt)


if __name__ == "__main__":
    try:
        main()
    except PermissionError as err:
        print(f"\nPERMISSION ERROR: {err}")
        sys.exit(1)
    except KeyboardInterrupt:
        pbar.finish()
        if active_state is not None:
            save_state(active_state)
            pct, cur_date = calc_date_progress(active_state)
            saved_count = len(load_jsonl_ids(LIST_JSONL))
            active_str = format_duration(active_state["stats"]["elapsed_seconds"])
            wall_sec = max(
                active_state["stats"]["elapsed_seconds"],
                (datetime.now(timezone.utc) - parse_iso(active_state["stats"]["first_started_at"])).total_seconds(),
            )
            print(
                f"Paused cleanly at {pct:.1f}% ({cur_date}) | {saved_count:,} chats saved | "
                f"Active: {active_str} | Total since start: {format_duration(wall_sec)}"
            )
            print(f"Run `python {script_name()}` again anytime to resume.")
        else:
            print("Paused cleanly.")