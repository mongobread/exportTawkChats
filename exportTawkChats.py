import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

BASE_URL = "https://api.tawk.to/v1"
PROPERTY_ID = "YOUR_PROPERTY_ID"

# Starts Feb 1, 2025 UTC (buffer before earliest chat)
EXPORT_START = datetime(2025, 2, 1, 0, 0, 0, tzinfo=timezone.utc)

# Adaptive chunk bounds (hours): expands in quiet months, shrinks in busy months
START_CHUNK_HOURS = 72     # 3 days initially
MIN_CHUNK_HOURS = 6        # 6 hours during heavy traffic
MAX_CHUNK_HOURS = 336      # 14 days during quiet traffic

# Set to True if chat.list returns empty messages arrays (Phase 1 stays cached!)
FETCH_VIA_CHAT_GET = False
# Confirm exact key name for chat.get in https://docs.tawk.to (e.g. "chatId" or "id")
CHAT_GET_ID_FIELD = "chatId"

# Checkpoint & output files (saved in the current folder)
STATE_FILE = Path(f"tawk_checkpoint_{PROPERTY_ID}.json")
LIST_JSONL = Path(f"tawk_list_{PROPERTY_ID}.jsonl")
FULL_JSONL = Path(f"tawk_full_{PROPERTY_ID}.jsonl")
FINAL_JSON = Path(f"tawk_chats_{PROPERTY_ID}.json")
FINAL_CSV = Path(f"tawk_chats_{PROPERTY_ID}.csv")

API_KEY = os.environ.get("TAWK_API_KEY", "").strip()
if not API_KEY:
    print("ERROR: TAWK_API_KEY is not set in this terminal.")
    print('  macOS/Zsh :  export TAWK_API_KEY="YOUR_API_KEY"')
    print('  PowerShell:  $env:TAWK_API_KEY = "YOUR_API_KEY"')
    sys.exit(1)

session = requests.Session()
session.auth = (API_KEY, "")  # HTTP Basic Auth: API key as username, blank password
session.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json",
})


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def interruptible_sleep(seconds: int) -> None:
    """Sleep in 1s slices so Ctrl+C exits immediately on Windows and macOS."""
    end_mono = time.monotonic() + max(0, seconds)
    while True:
        remaining = end_mono - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1.0, remaining))


def save_state(state: dict) -> None:
    """Atomically write checkpoint state (with brief retry for Windows file locks)."""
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
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        print(f"Resuming from checkpoint: {STATE_FILE} (phase={state['phase']})")
        return state

    state = {
        "property_id": PROPERTY_ID,
        "export_start": iso(EXPORT_START),
        "export_end": iso(datetime.now(timezone.utc)),
        "next_start": iso(EXPORT_START),
        "chunk_hours": START_CHUNK_HOURS,
        "pending_windows": [],   # Stack of [start_iso, end_iso, is_top_level]
        "phase": "list",         # "list" -> "list_done"
    }
    save_state(state)
    print(f"Started new export checkpoint: {STATE_FILE}")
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


def load_jsonl_records(path: Path) -> list:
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
        try:
            resp = session.post(url, json=payload, timeout=30)
        except requests.RequestException as exc:
            net_attempt += 1
            if net_attempt > max_net_retries:
                raise RuntimeError(f"Network error on {method} after {max_net_retries} retries: {exc}") from exc
            wait_s = min(60, 2 ** net_attempt)
            print(f"Network hiccup ({exc}). Retrying in {wait_s}s...")
            interruptible_sleep(wait_s)
            continue

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "").strip()
            try:
                wait_s = int(float(retry_after)) + 2
            except ValueError:
                wait_s = 60
            resume_local = (datetime.now() + timedelta(seconds=wait_s)).strftime("%I:%M:%S %p")
            print(f"Rate limited (429). Waiting {wait_s}s (resuming at {resume_local} local time)...")
            interruptible_sleep(wait_s)
            continue

        if resp.status_code >= 500:
            net_attempt += 1
            if net_attempt > max_net_retries:
                resp.raise_for_status()
            wait_s = min(60, 2 ** net_attempt)
            print(f"Server error ({resp.status_code}). Retrying in {wait_s}s...")
            interruptible_sleep(wait_s)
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
    print(f"Phase 1 (chat.list): {len(seen_ids)} unique chats already saved on disk.")

    while True:
        if not state["pending_windows"]:
            next_start = parse_iso(state["next_start"])
            if next_start >= export_end:
                state["phase"] = "list_done"
                save_state(state)
                print(f"Phase 1 complete! Total unique chats saved: {len(seen_ids)}")
                return

            chunk_hours = state.get("chunk_hours", START_CHUNK_HOURS)
            w_end = min(next_start + timedelta(hours=chunk_hours), export_end)
            state["pending_windows"].append([iso(next_start), iso(w_end), True])
            state["next_start"] = iso(w_end)
            save_state(state)

        # Peek top window so an interruption before completion retries it cleanly
        start_s, end_s, is_top_level = state["pending_windows"][-1]
        start_dt = parse_iso(start_s)
        end_dt = parse_iso(end_s)

        res = api_post("chat.list", {
            "propertyId": PROPERTY_ID,
            "size": 50,
            "startDate": start_s,
            "endDate": end_s,
        })
        chats = res.get("data") or []
        raw_total = res.get("total")
        span_sec = int((end_dt - start_dt).total_seconds())

        # Split ONLY if total > 50 (or if total is omitted and 50 items returned)
        needs_split = (raw_total > 50) if isinstance(raw_total, int) else (len(chats) >= 50)

        # Pop the completed/split window now that the API call succeeded
        state["pending_windows"].pop()

        if needs_split and span_sec >= 2:
            mid_dt = start_dt + timedelta(seconds=span_sec // 2)
            mid_s = iso(mid_dt)
            print(f"Splitting {start_s} -> {end_s} (total={raw_total})")
            # Push later half first so stack pops chronologically
            state["pending_windows"].append([mid_s, end_s, False])
            state["pending_windows"].append([start_s, mid_s, False])
            state["chunk_hours"] = max(MIN_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) // 2)
            save_state(state)
            continue

        if needs_split and span_sec < 2:
            print(f"WARNING: >50 chats inside 1s window {start_s} -> {end_s}; saving returned 50.")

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
            print(f"[Check] chat.list includes message text? {'YES' if has_msgs else 'NO (messages array is empty)'}")

        # Expand chunk size gently during quiet periods
        total_num = raw_total if isinstance(raw_total, int) else len(chats)
        if is_top_level and total_num <= 15:
            state["chunk_hours"] = min(MAX_CHUNK_HOURS, state.get("chunk_hours", START_CHUNK_HOURS) * 2)

        save_state(state)
        print(
            f"Saved {start_s} -> {end_s} "
            f"(+{len(new_chats)} new | total unique: {len(seen_ids)} | next chunk: {state['chunk_hours']}h)"
        )


def run_hydrate_phase() -> None:
    listed = load_jsonl_records(LIST_JSONL)
    done_ids = load_jsonl_ids(FULL_JSONL)
    remaining = [c.get("id") or c.get("_id") for c in listed if (c.get("id") or c.get("_id")) not in done_ids]

    print(f"Phase 2 (chat.get): {len(done_ids)} hydrated, {len(remaining)} remaining.")
    for idx, cid in enumerate(remaining, start=1):
        detail = api_post("chat.get", {"propertyId": PROPERTY_ID, CHAT_GET_ID_FIELD: cid})
        chat_obj = detail.get("data", detail)
        if isinstance(chat_obj, dict) and not (chat_obj.get("id") or chat_obj.get("_id")):
            chat_obj["id"] = cid
        append_jsonl(FULL_JSONL, [chat_obj])
        if idx % 25 == 0 or idx == len(remaining):
            print(f"Hydrated {len(done_ids) + idx}/{len(listed)} chats...")


def write_final_outputs(source_jsonl: Path) -> None:
    all_chats = load_jsonl_records(source_jsonl)

    with FINAL_JSON.open("w", encoding="utf-8") as f:
        json.dump(all_chats, f, ensure_ascii=False, indent=2)
    print(f"Wrote {len(all_chats)} chats to {FINAL_JSON}")

    msg_rows = 0
    with FINAL_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["chat_id", "visitor_name", "visitor_email", "msg_time", "sender_type", "sender_name", "message"])
        for chat in all_chats:
            cid = chat.get("id") or chat.get("_id") or ""
            visitor = chat.get("visitor") or {}
            v_name = visitor.get("name", "")
            v_email = visitor.get("email", "")
            for m in chat.get("messages") or []:
                sender = m.get("sender") or {}
                writer.writerow([
                    cid,
                    v_name,
                    v_email,
                    m.get("time", ""),
                    sender.get("t", ""),
                    sender.get("n", ""),
                    m.get("msg", ""),
                ])
                msg_rows += 1

    print(f"Wrote {msg_rows} message rows to {FINAL_CSV}")
    if all_chats and msg_rows == 0 and not FETCH_VIA_CHAT_GET:
        print(
            "\nNOTE: chat.list returned 0 messages across all chats. "
            "Set FETCH_VIA_CHAT_GET = True and re-run—Phase 1 is already saved and will be skipped!"
        )


def main() -> None:
    me = api_post("agent.me", {})
    print("Authenticated as:", me.get("data"))

    state = load_or_init_state()

    if state["phase"] != "list_done":
        run_list_phase(state)

    if FETCH_VIA_CHAT_GET:
        run_hydrate_phase()
        write_final_outputs(FULL_JSONL)
    else:
        write_final_outputs(LIST_JSONL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nPaused cleanly. All completed slices are saved—run the script again to resume.")