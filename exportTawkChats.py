import argparse
import csv
import html
import json
import math
import os
import re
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
TICKET_GET_ID_FIELD = "id"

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

TICKET_COLUMNS = [
    "id",
    "humanId",
    "createdOn",
    "updatedOn",
    "status",
    "priority",
    "type",
    "source",
    "deleted",
    "spam",
    "subject",
    "requesterName",
    "requesterEmail",
    "personId",
    "creatorName",
    "assigneeName",
    "tags",
    "messageCount",
    "transcript",
]

# Runtime globals initialized in configure()
PROPERTY_ID: str = ""
EXPORT_START: datetime = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
EXPORT_END_OVERRIDE: datetime | None = None
TAWK_SOURCE: str = "chats"        # chats | tickets | both
SEARCH_FILTER: str = ""           # case-insensitive email/keyword filter
DOC_FORMAT: str = "none"          # html | md | docx | all | none
FETCH_DETAIL: bool = False
REFORMAT_ONLY: bool = False

OUTPUT_ROOT: Path = Path("exported")
PROP_DIR: Path = Path("exported/tawk-export-default")

session = requests.Session()
session.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json",
})

active_state: dict | None = None
active_state_file: Path | None = None
active_list_jsonl: Path | None = None
last_flushed_mono: float = time.monotonic()


def script_name() -> str:
    return Path(sys.argv[0]).name or "exportTawkChats.py"


def _strip_inline_comment(val: str) -> str:
    """Strip unquoted trailing # comments while preserving quoted strings."""
    in_single = False
    in_double = False
    escaped = False
    out = []
    for ch in val:
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            out.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
            continue
        if ch == "#" and not in_single and not in_double:
            break
        out.append(ch)
    return "".join(out).strip()


def _unquote_env_value(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        return (
            inner.replace("\\n", "\n")
            .replace("\\r", "\r")
            .replace("\\t", "\t")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1]
    return s


def load_dotenv_file(env_path: Path, override: bool = False, quiet: bool = False) -> tuple[int, Path | None]:
    """Zero-dependency .env loader supporting KEY=VAL, optional 'export ', and quotes."""
    if not env_path.exists() or not env_path.is_file():
        return 0, None

    loaded = 0
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        cleaned = _unquote_env_value(_strip_inline_comment(raw_val))
        if override or key not in os.environ or os.environ.get(key, "") == "":
            os.environ[key] = cleaned
            loaded += 1

    if not quiet and loaded > 0:
        print(f"Loaded {loaded} variable(s) from {env_path}")
    return loaded, env_path


def init_dotenv(explicit_file: str | None, override: bool) -> None:
    """Load --env-file if provided, else search cwd then script directory for .env."""
    if explicit_file:
        target = Path(explicit_file)
        if not target.exists():
            print(f"ERROR: Specified env file not found: {target}")
            sys.exit(1)
        load_dotenv_file(target, override=override, quiet=False)
        return

    cwd_env = Path.cwd() / ".env"
    script_env = Path(__file__).resolve().parent / ".env"
    if cwd_env.exists():
        load_dotenv_file(cwd_env, override=override, quiet=False)
    elif script_env.exists():
        load_dotenv_file(script_env, override=override, quiet=False)


def slugify_filter(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return (slug[:max_len].rstrip("_") or "filtered")


def source_paths(kind: str) -> tuple[Path, Path, Path]:
    """Return (state_file, list_jsonl, full_jsonl) for 'chats' or 'tickets'."""
    if kind == "chats":
        return (
            PROP_DIR / f"tawk_checkpoint_{PROPERTY_ID}.json",
            PROP_DIR / f"tawk_list_{PROPERTY_ID}.jsonl",
            PROP_DIR / f"tawk_full_{PROPERTY_ID}.jsonl",
        )
    return (
        PROP_DIR / f"tawk_tickets_checkpoint_{PROPERTY_ID}.json",
        PROP_DIR / f"tawk_tickets_list_{PROPERTY_ID}.jsonl",
        PROP_DIR / f"tawk_tickets_full_{PROPERTY_ID}.jsonl",
    )


def file_timestamp_utc(dt: datetime | None = None) -> str:
    """UTC filename timestamp: YYYY-MM-DDTHH-MM-SS-mmmZ."""
    dt = (dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ms = dt.microsecond // 1000
    return dt.strftime("%Y-%m-%dT%H-%M-%S") + f"-{ms:03d}Z"


def make_output_stem(kind: str, prop_id: str, dt: datetime | None = None) -> Path:
    prefix = f"tawk_{kind}_{prop_id}"
    if SEARCH_FILTER:
        prefix = f"{prefix}-filter-{slugify_filter(SEARCH_FILTER)}"
    return PROP_DIR / f"{prefix}-{file_timestamp_utc(dt)}"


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


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def configure() -> None:
    """Load .env if present, then parse CLI arguments with env-var fallbacks."""
    global PROPERTY_ID, EXPORT_START, EXPORT_END_OVERRIDE
    global TAWK_SOURCE, SEARCH_FILTER, DOC_FORMAT
    global FETCH_DETAIL, REFORMAT_ONLY, OUTPUT_ROOT, PROP_DIR

    # Pre-scan for --env-file and --env-override before full argparse
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument("--env-file", default=None)
    pre_parser.add_argument("--env-override", action="store_true", default=False)
    pre_args, _ = pre_parser.parse_known_args()
    init_dotenv(pre_args.env_file, override=bool(pre_args.env_override))

    parser = argparse.ArgumentParser(
        description="Resumable bulk exporter for tawk.to REST API v1 chats and tickets."
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to a .env file to load (defaults to ./.env or script-directory .env if present).",
    )
    parser.add_argument(
        "--env-override",
        action="store_true",
        default=False,
        help="Allow values in the loaded .env file to overwrite existing shell environment variables.",
    )
    parser.add_argument(
        "-p", "--prop-id",
        default=os.environ.get("PROP_ID") or os.environ.get("TAWK_PROPERTY_ID"),
        help="Target tawk.to Property ID (or set PROP_ID in .env / environment).",
    )
    parser.add_argument(
        "--source",
        choices=["chats", "tickets", "both"],
        default=(os.environ.get("TAWK_SOURCE") or "chats").strip().lower(),
        help="Data source to export: chats | tickets | both (default: chats; env: TAWK_SOURCE).",
    )
    parser.add_argument(
        "--email", "--search",
        dest="search_filter",
        default=os.environ.get("TARGET_EMAIL") or "",
        help="Case-insensitive deep filter matching an email or keyword anywhere in a chat/ticket (env: TARGET_EMAIL).",
    )
    parser.add_argument(
        "--doc",
        choices=["html", "md", "docx", "all", "none"],
        default=(os.environ.get("DOC_FORMAT") or "none").strip().lower(),
        help="Generate readable transcript document: html | md | docx | all | none (default: none; env: DOC_FORMAT).",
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
        default=Path(os.environ.get("EXPORT_DIR") or "exported"),
        help="Root output directory for per-property export folders (default: exported; env: EXPORT_DIR).",
    )
    parser.add_argument(
        "--fetch-detail", "--fetch-chat-get",
        dest="fetch_detail",
        action="store_true",
        default=env_bool("FETCH_DETAIL") or env_bool("FETCH_VIA_CHAT_GET"),
        help="Hydrate each item via chat.get / ticket.get if list responses omit message arrays.",
    )
    parser.add_argument(
        "--reformat-only",
        action="store_true",
        default=env_bool("REFORMAT_ONLY"),
        help="Offline mode: filter and regenerate CSV/docs from existing local JSONL/JSON (0 API calls).",
    )
    args = parser.parse_args()

    prop_id = (args.prop_id or "").strip()
    if not prop_id:
        print("ERROR: Property ID is missing.")
        print('  .env file :  Add PROP_ID=YOUR_PROPERTY_ID to .env (see .env.example)')
        print('  macOS/Zsh :  export PROP_ID="YOUR_PROPERTY_ID"')
        print('  PowerShell:  $env:PROP_ID = "YOUR_PROPERTY_ID"')
        print(f"  CLI flag  :  python {script_name()} --prop-id YOUR_PROPERTY_ID")
        sys.exit(1)

    PROPERTY_ID = prop_id
    TAWK_SOURCE = args.source
    SEARCH_FILTER = (args.search_filter or "").strip()
    DOC_FORMAT = args.doc
    FETCH_DETAIL = bool(args.fetch_detail)
    REFORMAT_ONLY = bool(args.reformat_only)

    if not REFORMAT_ONLY:
        api_key = os.environ.get("TAWK_API_KEY", "").strip()
        if not api_key:
            print("ERROR: TAWK_API_KEY is not set.")
            print('  .env file :  Add TAWK_API_KEY=YOUR_API_KEY and PROP_ID=YOUR_PROPERTY_ID to .env')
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


def save_state(state: dict, state_file: Path) -> None:
    """Atomically write checkpoint state (with elapsed time committed)."""
    flush_elapsed(state)
    tmp = state_file.with_suffix(".json.tmp")
    data = json.dumps(state, ensure_ascii=False, indent=2)
    tmp.write_text(data, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, state_file)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.15)


def load_or_init_state(kind: str, state_file: Path, list_jsonl: Path) -> dict:
    global active_state, active_state_file, active_list_jsonl, last_flushed_mono
    last_flushed_mono = time.monotonic()
    active_state_file = state_file
    active_list_jsonl = list_jsonl

    if state_file.exists():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        ensure_stats(state)
        state["stats"]["sessions"] += 1
        active_state = state
        save_state(state, state_file)
        print(
            f"Resuming {kind} from checkpoint: {state_file} "
            f"(phase={state['phase']} | session #{state['stats']['sessions']} | "
            f"prior active time: {format_duration(state['stats']['elapsed_seconds'])})"
        )
        return state

    now_iso = iso(datetime.now(timezone.utc))
    end_iso = iso(EXPORT_END_OVERRIDE) if EXPORT_END_OVERRIDE else now_iso
    state = {
        "property_id": PROPERTY_ID,
        "source": kind,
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
    save_state(state, state_file)
    print(f"Started new {kind} checkpoint: {state_file}")
    print(f"Target Property: {PROPERTY_ID} | Source: {kind} | Range: {state['export_start']} -> {state['export_end']}")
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


def run_list_phase(kind: str, state: dict, state_file: Path, list_jsonl: Path) -> None:
    list_method = "chat.list" if kind == "chats" else "ticket.list"
    export_end = parse_iso(state["export_end"])
    seen_ids = load_jsonl_ids(list_jsonl)
    checked_content_sample = False

    start_pct, cur_date = calc_date_progress(state)
    pbar.eta_fn = make_eta_fn(start_pct, time.monotonic(), lambda: calc_date_progress(state)[0])

    print(f"Phase 1 ({list_method}): {len(seen_ids):,} unique {kind} already saved on disk.")
    pbar.update(pct=start_pct, meta=f"{cur_date} | {len(seen_ids):,} {kind}", status="Starting...")

    while True:
        if not state["pending_windows"]:
            next_start = parse_iso(state["next_start"])
            if next_start >= export_end:
                state["phase"] = "list_done"
                save_state(state, state_file)
                pbar.eta_fn = None
                pbar.update(pct=100.0, meta=f"{state['export_end'][:10]} | {len(seen_ids):,} {kind}", status="Done!")
                pbar.finish()
                return

            chunk_hours = state.get("chunk_hours", START_CHUNK_HOURS)
            w_end = min(next_start + timedelta(hours=chunk_hours), export_end)
            state["pending_windows"].append([iso(next_start), iso(w_end), True])
            state["next_start"] = iso(w_end)
            save_state(state, state_file)

        start_s, end_s, is_top_level = state["pending_windows"][-1]
        start_dt = parse_iso(start_s)
        end_dt = parse_iso(end_s)

        pct, cur_date = calc_date_progress(state)
        pbar.update(pct=pct, meta=f"{cur_date} | {len(seen_ids):,} {kind}", status="Fetching...")

        res = api_post(list_method, {
            "propertyId": PROPERTY_ID,
            "size": 50,
            "startDate": start_s,
            "endDate": end_s,
        })
        items = res.get("data") or []
        raw_total = res.get("total")
        span_sec = int((end_dt - start_dt).total_seconds())

        needs_split = (raw_total > 50) if isinstance(raw_total, int) else (len(items) >= 50)
        state["pending_windows"].pop()

        if needs_split and span_sec >= 2:
            mid_dt = start_dt + timedelta(seconds=span_sec // 2)
            mid_s = iso(mid_dt)
            state["pending_windows"].append([mid_s, end_s, False])
            state["pending_windows"].append([start_s, mid_s, False])
            state["chunk_hours"] = max(MIN_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) // 2)
            state["stats"]["splits"] += 1
            save_state(state, state_file)
            pbar.update(status=f"Split {start_s[:10]} (total={raw_total})")
            continue

        if needs_split and span_sec < 2:
            pbar.log(f"WARNING: >50 {kind} inside 1s window {start_s} -> {end_s}; saving returned 50.")

        new_items = []
        for item in items:
            rid = item.get("id") or item.get("_id")
            if rid and rid not in seen_ids:
                seen_ids.add(rid)
                new_items.append(item)

        append_jsonl(list_jsonl, new_items)

        if not checked_content_sample and items:
            checked_content_sample = True
            has_body = any(
                bool(x.get("messages") or x.get("message") or x.get("comments") or x.get("replies"))
                for x in items
            )
            pbar.log(
                f"[Check] {list_method} includes message text? "
                f"{'YES' if has_body else 'NO (re-run with --fetch-detail)'}"
            )

        total_num = raw_total if isinstance(raw_total, int) else len(items)
        if is_top_level and total_num <= 15:
            state["chunk_hours"] = min(MAX_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) * 2)

        save_state(state, state_file)
        pct, cur_date = calc_date_progress(state)
        pbar.update(
            pct=pct,
            meta=f"{cur_date} | {len(seen_ids):,} {kind}",
            status=f"+{len(new_items)} (chunk {state['chunk_hours']}h)",
        )


def run_hydrate_phase(kind: str, state: dict, state_file: Path, list_jsonl: Path, full_jsonl: Path) -> None:
    get_method = "chat.get" if kind == "chats" else "ticket.get"
    id_field = CHAT_GET_ID_FIELD if kind == "chats" else TICKET_GET_ID_FIELD

    listed = load_jsonl_records(list_jsonl)
    done_ids = load_jsonl_ids(full_jsonl)
    remaining = [c.get("id") or c.get("_id") for c in listed if (c.get("id") or c.get("_id")) not in done_ids]

    total = max(1, len(listed))
    done_count = len(done_ids)
    current_count = [done_count]
    start_pct = (done_count / total) * 100.0
    pbar.eta_fn = make_eta_fn(start_pct, time.monotonic(), lambda: (current_count[0] / total) * 100.0)

    print(f"Phase 2 ({get_method}): {done_count:,} hydrated, {len(remaining):,} remaining.")
    pbar.update(pct=start_pct, meta=f"{done_count:,}/{len(listed):,} {kind}", status="Hydrating...")

    for idx, rid in enumerate(remaining, start=1):
        detail = api_post(get_method, {"propertyId": PROPERTY_ID, id_field: rid})
        obj = detail.get("data", detail)
        if isinstance(obj, dict) and not (obj.get("id") or obj.get("_id")):
            obj["id"] = rid
        append_jsonl(full_jsonl, [obj])
        current_count[0] = done_count + idx
        if idx % 10 == 0 or idx == len(remaining):
            save_state(state, state_file)
        pbar.update(
            pct=(current_count[0] / total) * 100.0,
            meta=f"{current_count[0]:,}/{len(listed):,} {kind}",
            status="Hydrating...",
        )

    pbar.eta_fn = None
    pbar.update(pct=100.0, meta=f"{len(listed):,}/{len(listed):,} {kind}", status="Done!")
    pbar.finish()


# ---------------------------------------------------------------------------
# Deep case-insensitive filtering
# ---------------------------------------------------------------------------

def record_matches_query(obj, needle_lower: str) -> bool:
    """Recursively check whether any string value in a chat/ticket JSON contains needle_lower."""
    if not needle_lower:
        return True
    if isinstance(obj, str):
        return needle_lower in obj.lower()
    if isinstance(obj, dict):
        return any(record_matches_query(v, needle_lower) for v in obj.values())
    if isinstance(obj, list):
        return any(record_matches_query(v, needle_lower) for v in obj)
    return False


def apply_filter(records: list[dict], query: str) -> list[dict]:
    needle = query.strip().lower()
    if not needle:
        return records
    return [r for r in records if record_matches_query(r, needle)]


# ---------------------------------------------------------------------------
# Chat & Ticket CSV formatting
# ---------------------------------------------------------------------------

def bool_str(val) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if val is None:
        return ""
    return str(val)


def join_tags(tags_raw) -> str:
    if isinstance(tags_raw, list):
        return ", ".join(str(t) for t in tags_raw if t is not None and str(t) != "")
    if tags_raw is None:
        return ""
    return str(tags_raw)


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
    if msg_text is None:
        msg_text = m.get("message")
    if msg_text is None:
        msg_text = m.get("body")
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
        "tags": join_tags(chat.get("tags")),
        "transcript": "\n".join(transcript_lines),
    }
    return row, len(transcript_lines)


def _extract_person(obj) -> tuple[str, str]:
    if isinstance(obj, dict):
        name = str(obj.get("name") or obj.get("n") or "").strip()
        email = str(obj.get("email") or "").strip()
        return name, email
    if isinstance(obj, str):
        return obj.strip(), ""
    return "", ""


def extract_ticket_events(ticket: dict) -> list[dict]:
    """Normalize ticket initial message and reply/message threads into uniform event dicts."""
    events: list[dict] = []
    req_name, req_email = _extract_person(ticket.get("requester"))
    req_label = req_name or req_email or "Requester"

    initial_msg = ticket.get("message")
    if isinstance(initial_msg, str) and initial_msg.strip():
        events.append({
            "time": str(ticket.get("createdOn") or ticket.get("createdAt") or ""),
            "speaker": f"{req_label} (requester)",
            "role": "visitor",
            "body": initial_msg.strip(),
        })

    thread = ticket.get("messages") or ticket.get("comments") or ticket.get("replies") or []
    if isinstance(thread, list):
        for m in thread:
            if not isinstance(m, dict):
                continue
            ts = str(m.get("time") or m.get("createdOn") or m.get("createdAt") or "")
            sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
            author = m.get("author") if isinstance(m.get("author"), dict) else {}
            stype = str(sender.get("t") or sender.get("type") or author.get("type") or "").strip().lower()
            sname = str(sender.get("n") or sender.get("name") or author.get("name") or "").strip()
            semail = str(sender.get("email") or author.get("email") or "").strip()

            if stype in ("a", "agent", "user"):
                role = "agent"
                speaker = f"{sname or semail or 'Agent'} (agent)"
            elif stype in ("s", "system"):
                role = "system"
                speaker = "System"
            else:
                role = "visitor"
                speaker = f"{sname or semail or req_label} (requester)"

            body = format_message_body(m)
            if initial_msg and len(events) == 1 and body.strip() == str(initial_msg).strip():
                continue
            events.append({
                "time": ts,
                "speaker": speaker,
                "role": role,
                "body": body,
            })

    return events


def build_ticket_row(ticket: dict) -> tuple[dict, int]:
    """Convert one ticket JSON object into a structured CSV row."""
    tid = ticket.get("id") or ticket.get("_id") or ""
    req_name, req_email = _extract_person(ticket.get("requester"))
    creator_name, _ = _extract_person(ticket.get("creator"))
    assignee_name, _ = _extract_person(ticket.get("assignee"))
    events = extract_ticket_events(ticket)

    transcript_lines = []
    for ev in events:
        prefix = f"[{ev['time']}] {ev['speaker']}:" if ev["time"] else f"{ev['speaker']}:"
        transcript_lines.append(f"{prefix} {ev['body']}" if ev["body"] else prefix)

    row = {
        "id": tid,
        "humanId": ticket.get("humanId") or "",
        "createdOn": ticket.get("createdOn") or ticket.get("createdAt") or "",
        "updatedOn": ticket.get("updatedOn") or ticket.get("updatedAt") or "",
        "status": str(ticket.get("status") or ""),
        "priority": str(ticket.get("priority") or ""),
        "type": str(ticket.get("type") or ""),
        "source": str(ticket.get("source") or ""),
        "deleted": bool_str(ticket.get("deleted")),
        "spam": bool_str(ticket.get("spam")),
        "subject": str(ticket.get("subject") or ""),
        "requesterName": req_name,
        "requesterEmail": req_email,
        "personId": ticket.get("personId") or "",
        "creatorName": creator_name,
        "assigneeName": assignee_name,
        "tags": join_tags(ticket.get("tags")),
        "messageCount": len(events),
        "transcript": "\n".join(transcript_lines),
    }
    return row, len(events)


def extract_chat_events(chat: dict) -> list[dict]:
    visitor = chat.get("visitor") if isinstance(chat.get("visitor"), dict) else {}
    v_name = visitor.get("name") or visitor.get("email") or "Visitor"
    events: list[dict] = []
    raw_messages = chat.get("messages") if isinstance(chat.get("messages"), list) else []
    for m in raw_messages:
        if not isinstance(m, dict):
            continue
        ts = str(m.get("time") or "")
        sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
        stype = str(sender.get("t") or "").strip().lower()
        sname = str(sender.get("n") or "").strip()
        if stype == "a":
            role = "agent"
            speaker = f"{sname or 'Agent'} (agent)"
        elif stype == "v":
            role = "visitor"
            speaker = f"{sname or v_name} (visitor)"
        elif stype == "s":
            role = "system"
            speaker = "System"
        else:
            role = "system"
            speaker = sname or stype or "Unknown"
        events.append({
            "time": ts,
            "speaker": speaker,
            "role": role,
            "body": format_message_body(m),
        })
    return events


# ---------------------------------------------------------------------------
# Readable Document Exporters (HTML, Markdown, optional DOCX)
# ---------------------------------------------------------------------------

def highlight_html(text: str, query: str) -> str:
    escaped = html.escape(text)
    if not query:
        return escaped
    pattern = re.compile(re.escape(html.escape(query)), re.IGNORECASE)
    return pattern.sub(lambda m: f"<mark>{m.group(0)}</mark>", escaped)


def build_record_summary(kind: str, rec: dict) -> dict:
    if kind == "tickets":
        req_name, req_email = _extract_person(rec.get("requester"))
        human_id = rec.get("humanId")
        title_id = f"#{human_id}" if human_id else (rec.get("id") or rec.get("_id") or "")
        subject = str(rec.get("subject") or "(No Subject)")
        return {
            "title": f"Ticket {title_id} — {subject}",
            "id": str(rec.get("id") or rec.get("_id") or ""),
            "created": str(rec.get("createdOn") or rec.get("createdAt") or ""),
            "status": str(rec.get("status") or ""),
            "contact": " ".join(x for x in (req_name, f"<{req_email}>" if req_email else "") if x),
            "tags": join_tags(rec.get("tags")),
            "events": extract_ticket_events(rec),
        }

    visitor = rec.get("visitor") if isinstance(rec.get("visitor"), dict) else {}
    v_name = str(visitor.get("name") or "").strip()
    v_email = str(visitor.get("email") or "").strip()
    cid = str(rec.get("id") or rec.get("_id") or "")
    return {
        "title": f"Chat {cid}",
        "id": cid,
        "created": str(rec.get("createdOn") or rec.get("createdAt") or ""),
        "status": str(rec.get("status") or ""),
        "contact": " ".join(x for x in (v_name, f"<{v_email}>" if v_email else "") if x),
        "tags": join_tags(rec.get("tags")),
        "events": extract_chat_events(rec),
    }


def write_html_doc(kind: str, records: list[dict], out_path: Path) -> None:
    title = f"tawk.to {kind.title()} Export — {PROPERTY_ID}"
    filter_note = f"Filter: {SEARCH_FILTER}" if SEARCH_FILTER else "Filter: None (all records)"

    cards_html: list[str] = []
    for idx, rec in enumerate(records, start=1):
        meta = build_record_summary(kind, rec)
        badges = []
        if meta["status"]:
            badges.append(f'<span class="badge">{highlight_html(meta["status"], SEARCH_FILTER)}</span>')
        if meta["created"]:
            badges.append(f'<span class="meta-item">Created: {html.escape(meta["created"])}</span>')
        if meta["contact"]:
            badges.append(f'<span class="meta-item">Contact: {highlight_html(meta["contact"], SEARCH_FILTER)}</span>')
        if meta["tags"]:
            badges.append(f'<span class="meta-item">Tags: {highlight_html(meta["tags"], SEARCH_FILTER)}</span>')

        msgs_html = []
        for ev in meta["events"]:
            body_html = highlight_html(ev["body"], SEARCH_FILTER).replace("\n", "<br>")
            msgs_html.append(
                f'<div class="msg role-{html.escape(ev["role"])}">'
                f'<div class="msg-head"><strong>{highlight_html(ev["speaker"], SEARCH_FILTER)}</strong>'
                f'<span class="ts">{html.escape(ev["time"])}</span></div>'
                f'<div class="msg-body">{body_html}</div>'
                f"</div>"
            )
        if not msgs_html:
            msgs_html.append('<div class="msg role-system"><em>No message content recorded.</em></div>')

        cards_html.append(
            f'<section class="card">'
            f'<h2>{idx}. {highlight_html(meta["title"], SEARCH_FILTER)}</h2>'
            f'<div class="meta-bar">{" ".join(badges)}</div>'
            f'<div class="thread">{"".join(msgs_html)}</div>'
            f"</section>"
        )

    doc_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f6f8fa; color: #1f2328; margin: 0; padding: 24px; line-height: 1.5; }}
  .container {{ max-width: 960px; margin: 0 auto; }}
  header {{ background: #ffffff; border: 1px solid #d0d7de; border-radius: 10px; padding: 20px 24px; margin-bottom: 20px; }}
  header h1 {{ margin: 0 0 8px 0; font-size: 1.5rem; }}
  .summary {{ color: #57606a; font-size: 0.95rem; }}
  .card {{ background: #ffffff; border: 1px solid #d0d7de; border-radius: 10px; padding: 18px 22px; margin-bottom: 18px; page-break-inside: avoid; }}
  .card h2 {{ margin: 0 0 10px 0; font-size: 1.15rem; }}
  .meta-bar {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; font-size: 0.85rem; color: #57606a; }}
  .badge {{ background: #ddf4ff; color: #0969da; padding: 2px 8px; border-radius: 12px; font-weight: 600; }}
  .msg {{ border-left: 3px solid #d0d7de; padding: 8px 12px; margin: 8px 0; border-radius: 0 6px 6px 0; background: #f6f8fa; }}
  .role-agent {{ border-left-color: #1f883d; background: #f0fff4; }}
  .role-visitor {{ border-left-color: #0969da; background: #f3f9ff; }}
  .role-system {{ border-left-color: #8c959f; background: #f6f8fa; color: #57606a; }}
  .msg-head {{ display: flex; justify-content: space-between; gap: 12px; font-size: 0.85rem; margin-bottom: 4px; }}
  .ts {{ color: #6e7781; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8rem; }}
  .msg-body {{ white-space: pre-wrap; word-break: break-word; font-size: 0.95rem; }}
  mark {{ background: #fff176; color: #111; padding: 0 2px; border-radius: 2px; }}
  @media print {{ body {{ background: #fff; padding: 0; }} .card {{ box-shadow: none; }} }}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>{html.escape(title)}</h1>
    <div class="summary">{html.escape(filter_note)} &middot; Records: {len(records):,} &middot; Generated: {iso(datetime.now(timezone.utc))}</div>
  </header>
  {"".join(cards_html) if cards_html else '<div class="card"><p>No matching records found.</p></div>'}
</div>
</body>
</html>
"""
    out_path.write_text(doc_html, encoding="utf-8")


def write_markdown_doc(kind: str, records: list[dict], out_path: Path) -> None:
    lines = [
        f"# tawk.to {kind.title()} Export — `{PROPERTY_ID}`",
        "",
        f"- **Generated (UTC):** {iso(datetime.now(timezone.utc))}",
        f"- **Filter:** `{SEARCH_FILTER}`" if SEARCH_FILTER else "- **Filter:** None (all records)",
        f"- **Matching Records:** {len(records):,}",
        "",
        "---",
        "",
    ]
    for idx, rec in enumerate(records, start=1):
        meta = build_record_summary(kind, rec)
        lines.append(f"## {idx}. {meta['title']}")
        lines.append("")
        if meta["created"]:
            lines.append(f"- **Created:** {meta['created']}")
        if meta["status"]:
            lines.append(f"- **Status:** {meta['status']}")
        if meta["contact"]:
            lines.append(f"- **Contact:** {meta['contact']}")
        if meta["tags"]:
            lines.append(f"- **Tags:** {meta['tags']}")
        lines.append("")
        if not meta["events"]:
            lines.append("_No message content recorded._")
            lines.append("")
        else:
            for ev in meta["events"]:
                ts_part = f" (`{ev['time']}`)" if ev["time"] else ""
                lines.append(f"**{ev['speaker']}**{ts_part}:")
                for body_line in (ev["body"] or "").splitlines() or [""]:
                    lines.append(f"> {body_line}")
                lines.append("")
        lines.append("---")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def write_docx_doc(kind: str, records: list[dict], out_path: Path) -> bool:
    try:
        from docx import Document
    except ImportError:
        print(
            "NOTE: Skipping .docx generation because 'python-docx' is not installed. "
            "Install it with: python -m pip install python-docx"
        )
        return False

    doc = Document()
    doc.add_heading(f"tawk.to {kind.title()} Export — {PROPERTY_ID}", level=0)
    filter_desc = SEARCH_FILTER if SEARCH_FILTER else "None (all records)"
    doc.add_paragraph(
        f"Filter: {filter_desc} | Records: {len(records):,} | Generated: {iso(datetime.now(timezone.utc))}"
    )

    for idx, rec in enumerate(records, start=1):
        meta = build_record_summary(kind, rec)
        doc.add_heading(f"{idx}. {meta['title']}", level=1)
        meta_parts = [
            f"Created: {meta['created']}" if meta["created"] else "",
            f"Status: {meta['status']}" if meta["status"] else "",
            f"Contact: {meta['contact']}" if meta["contact"] else "",
            f"Tags: {meta['tags']}" if meta["tags"] else "",
        ]
        meta_line = " | ".join(p for p in meta_parts if p)
        if meta_line:
            p_meta = doc.add_paragraph()
            run_meta = p_meta.add_run(meta_line)
            run_meta.italic = True

        if not meta["events"]:
            doc.add_paragraph("No message content recorded.")
        else:
            for ev in meta["events"]:
                p = doc.add_paragraph()
                header = f"[{ev['time']}] {ev['speaker']}: " if ev["time"] else f"{ev['speaker']}: "
                p.add_run(header).bold = True
                p.add_run(ev["body"] or "")

    doc.save(str(out_path))
    return True


def write_readable_docs(kind: str, records: list[dict], stem: Path) -> list[Path]:
    if DOC_FORMAT == "none":
        return []
    written: list[Path] = []
    if DOC_FORMAT in ("html", "all"):
        p = Path(f"{stem}.html")
        write_html_doc(kind, records, p)
        written.append(p)
    if DOC_FORMAT in ("md", "all"):
        p = Path(f"{stem}.md")
        write_markdown_doc(kind, records, p)
        written.append(p)
    if DOC_FORMAT in ("docx", "all"):
        p = Path(f"{stem}.docx")
        if write_docx_doc(kind, records, p):
            written.append(p)
    return written


# ---------------------------------------------------------------------------
# Local Loading, Exporting & Reporting
# ---------------------------------------------------------------------------

def load_local_records(kind: str, list_jsonl: Path, full_jsonl: Path) -> list[dict]:
    primary = full_jsonl if (FETCH_DETAIL and full_jsonl.exists()) else list_jsonl
    if primary.exists():
        return load_jsonl_records(primary)

    candidates = sorted(
        PROP_DIR.glob(f"tawk_{kind}_{PROPERTY_ID}-*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if kind == "chats":
        candidates.extend(sorted(
            Path(".").glob(f"tawk_chats_{PROPERTY_ID}-*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ))
        legacy_json = Path(f"tawk_chats_{PROPERTY_ID}.json")
        if legacy_json.exists():
            candidates.append(legacy_json)

    for cand in candidates:
        if cand.exists():
            print(f"Loading existing {kind} archive: {cand}")
            data = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    return []


def write_final_outputs(
    kind: str,
    records: list[dict],
    stem: Path,
    write_json: bool = True,
) -> tuple[int, int, list[Path]]:
    def sort_key(r: dict) -> str:
        c_on = r.get("createdOn") or r.get("createdAt")
        if c_on:
            return str(c_on)
        msgs = r.get("messages") or []
        if msgs and isinstance(msgs[0], dict):
            return str(msgs[0].get("time") or "")
        return ""

    records = sorted(records, key=sort_key)

    final_json = Path(f"{stem}.json")
    final_csv = Path(f"{stem}.csv")

    if write_json:
        with final_json.open("w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2)

    columns = DEVOPS_COLUMNS if kind == "chats" else TICKET_COLUMNS
    row_builder = build_devops_row if kind == "chats" else build_ticket_row

    total_events = 0
    with final_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()
        for rec in records:
            row, event_count = row_builder(rec)
            writer.writerow(row)
            total_events += event_count

    doc_paths = write_readable_docs(kind, records, stem)

    if records and total_events == 0 and not FETCH_DETAIL and not REFORMAT_ONLY:
        print(
            f"\nNOTE: {kind} list returned 0 message events. "
            "Re-run with --fetch-detail — Phase 1 is already saved and will be skipped!"
        )
    return len(records), total_events, doc_paths


def print_and_save_report(
    kind: str,
    state: dict,
    state_file: Path,
    total_cached: int,
    exported_count: int,
    total_events: int,
    stem: Path,
    doc_paths: list[Path],
    completed_dt: datetime,
) -> None:
    completed_iso = iso(completed_dt)
    state["stats"]["completed_at"] = completed_iso
    save_state(state, state_file)

    stats = state["stats"]
    total_active = float(stats.get("elapsed_seconds", 0.0))
    first_started = stats["first_started_at"]
    raw_wall_clock = (parse_iso(completed_iso) - parse_iso(first_started)).total_seconds()
    total_wall_clock = max(total_active, raw_wall_clock)
    paused_between = max(0.0, total_wall_clock - total_active)

    wait_sec = float(stats.get("rate_limit_wait_seconds", 0.0))
    active_fetch_sec = max(0.0, total_active - wait_sec)
    items_per_min = (total_cached / (total_active / 60.0)) if total_active > 0 else 0.0

    final_json = Path(f"{stem}.json")
    final_csv = Path(f"{stem}.csv")
    report_txt = Path(f"{stem}_report.txt")

    json_size = format_size(final_json.stat().st_size) if final_json.exists() else "N/A"
    csv_size = format_size(final_csv.stat().st_size) if final_csv.exists() else "N/A"
    col_count = len(DEVOPS_COLUMNS) if kind == "chats" else len(TICKET_COLUMNS)

    lines = [
        "=" * 70,
        f"                  TAWK.TO {kind.upper()} EXPORT REPORT",
        "=" * 70,
        f"Property ID             : {PROPERTY_ID}",
        f"Source                  : {kind}",
        f"Filter Query            : {SEARCH_FILTER or '(none)'}",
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
        f"Average Speed           : {items_per_min:.1f} {kind}/min (active time)",
        "-" * 70,
        f"Total Cached {kind.title():<11}: {total_cached:,}",
        f"Exported After Filter   : {exported_count:,}",
        f"Total Transcript Events : {total_events:,}",
        f"API Calls / Splits      : {stats['api_calls']:,} calls / {stats['splits']:,} splits",
        "-" * 70,
        f"CSV Export ({col_count}-col)     : {final_csv.name} ({csv_size})",
        f"JSON Archive            : {final_json.name} ({json_size})",
    ]
    for dp in doc_paths:
        dp_size = format_size(dp.stat().st_size) if dp.exists() else "N/A"
        lines.append(f"Readable Document       : {dp.name} ({dp_size})")
    lines.extend([
        f"Report File             : {report_txt.name}",
        "=" * 70,
    ])
    report_text = "\n".join(lines)
    report_txt.write_text(report_text + "\n", encoding="utf-8")
    print("\n" + report_text)


def process_source(kind: str) -> None:
    state_file, list_jsonl, full_jsonl = source_paths(kind)

    if REFORMAT_ONLY:
        all_records = load_local_records(kind, list_jsonl, full_jsonl)
        if not all_records:
            print(f"ERROR: No local {kind} JSONL or JSON archive found for property '{PROPERTY_ID}' in {PROP_DIR}.")
            return
        filtered = apply_filter(all_records, SEARCH_FILTER)
        stem = make_output_stem(kind, PROPERTY_ID, datetime.now(timezone.utc))
        exported_count, total_events, doc_paths = write_final_outputs(kind, filtered, stem, write_json=bool(SEARCH_FILTER))
        csv_path = Path(f"{stem}.csv")
        filter_msg = f" (matched '{SEARCH_FILTER}' from {len(all_records):,} cached)" if SEARCH_FILTER else ""
        print(
            f"Reformatted {exported_count:,} {kind}{filter_msg} ({total_events:,} transcript events) -> "
            f"{csv_path} ({format_size(csv_path.stat().st_size)})"
        )
        for dp in doc_paths:
            print(f"  Readable document -> {dp} ({format_size(dp.stat().st_size)})")
        return

    state = load_or_init_state(kind, state_file, list_jsonl)
    pbar.elapsed_fn = lambda: get_total_elapsed(state)

    if state["phase"] != "list_done":
        run_list_phase(kind, state, state_file, list_jsonl)

    if FETCH_DETAIL:
        run_hydrate_phase(kind, state, state_file, list_jsonl, full_jsonl)

    all_records = load_local_records(kind, list_jsonl, full_jsonl)
    filtered = apply_filter(all_records, SEARCH_FILTER)
    completed_dt = datetime.now(timezone.utc)
    stem = make_output_stem(kind, PROPERTY_ID, completed_dt)
    exported_count, total_events, doc_paths = write_final_outputs(kind, filtered, stem, write_json=True)
    print_and_save_report(
        kind, state, state_file, len(all_records), exported_count, total_events, stem, doc_paths, completed_dt
    )


def main() -> None:
    configure()
    sources = ["chats", "tickets"] if TAWK_SOURCE == "both" else [TAWK_SOURCE]

    if not REFORMAT_ONLY:
        me = api_post("agent.me", {})
        print("Authenticated as:", me.get("data"))

    for kind in sources:
        process_source(kind)


if __name__ == "__main__":
    try:
        main()
    except PermissionError as err:
        print(f"\nPERMISSION ERROR: {err}")
        sys.exit(1)
    except KeyboardInterrupt:
        pbar.finish()
        if active_state is not None and active_state_file is not None and active_list_jsonl is not None:
            save_state(active_state, active_state_file)
            pct, cur_date = calc_date_progress(active_state)
            saved_count = len(load_jsonl_ids(active_list_jsonl))
            active_str = format_duration(active_state["stats"]["elapsed_seconds"])
            wall_sec = max(
                active_state["stats"]["elapsed_seconds"],
                (datetime.now(timezone.utc) - parse_iso(active_state["stats"]["first_started_at"])).total_seconds(),
            )
            print(
                f"Paused cleanly at {pct:.1f}% ({cur_date}) | {saved_count:,} records saved | "
                f"Active: {active_str} | Total since start: {format_duration(wall_sec)}"
            )
            print(f"Run `python {script_name()}` again anytime to resume.")
        else:
            print("Paused cleanly.")