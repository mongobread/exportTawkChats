# v0.1.0 — Initial Bulk Exporter
import csv
import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests

BASE_URL = "https://api.tawk.to/v1"
PROPERTY_ID = "YOUR_PROPERTY_ID"
API_KEY = os.environ["TAWK_API_KEY"]

EXPORT_START = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
EXPORT_END = datetime.now(timezone.utc)
INITIAL_CHUNK = timedelta(days=7)

FETCH_VIA_CHAT_GET = False
CHAT_GET_ID_FIELD = "chatId"

session = requests.Session()
session.auth = (API_KEY, "")
session.headers.update({"Content-Type": "application/json", "Accept": "application/json"})


def api_post(method: str, payload: dict, max_retries: int = 6) -> dict:
    url = f"{BASE_URL}/{method}"
    for attempt in range(max_retries):
        resp = session.post(url, json=payload, timeout=30)
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            wait_s = int(retry_after) if (retry_after and retry_after.isdigit()) else (2 ** attempt)
            print(f"Rate limited (429). Waiting {wait_s}s before retry...")
            time.sleep(wait_s)
            continue
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            raise RuntimeError(f"API error on {method}: {body}")
        return body
    raise RuntimeError(f"Exceeded retries for {method}")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_window(start_dt: datetime, end_dt: datetime, collected: dict) -> None:
    res = api_post("chat.list", {
        "propertyId": PROPERTY_ID, "size": 50,
        "startDate": iso(start_dt), "endDate": iso(end_dt),
    })
    chats = res.get("data", [])
    total = res.get("total", len(chats))
    if (total > 50 or len(chats) >= 50) and (end_dt - start_dt) > timedelta(seconds=1):
        mid_dt = start_dt + (end_dt - start_dt) / 2
        print(f"Splitting {iso(start_dt)} -> {iso(end_dt)} (total={total})")
        fetch_window(start_dt, mid_dt, collected)
        fetch_window(mid_dt, end_dt, collected)
        return
    for chat in chats:
        chat_id = chat.get("id")
        if chat_id and chat_id not in collected:
            collected[chat_id] = chat


def main() -> None:
    me = api_post("agent.me", {})
    print("Authenticated as:", me.get("data"))
    collected = {}
    cursor = EXPORT_START
    while cursor < EXPORT_END:
        window_end = min(cursor + INITIAL_CHUNK, EXPORT_END)
        fetch_window(cursor, window_end, collected)
        print(f"Scanned {iso(cursor)} -> {iso(window_end)} | Unique chats so far: {len(collected)}")
        cursor = window_end

    if FETCH_VIA_CHAT_GET:
        all_chats = [api_post("chat.get", {"propertyId": PROPERTY_ID, CHAT_GET_ID_FIELD: cid}).get("data") for cid in collected]
    else:
        all_chats = list(collected.values())

    with open(f"tawk_chats_{PROPERTY_ID}.json", "w", encoding="utf-8") as f:
        json.dump(all_chats, f, ensure_ascii=False, indent=2)

    with open(f"tawk_chats_{PROPERTY_ID}.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["chat_id", "visitor_name", "visitor_email", "msg_time", "sender_type", "sender_name", "message"])
        for chat in all_chats:
            cid = chat.get("id", "")
            visitor = chat.get("visitor") or {}
            for m in chat.get("messages", []):
                sender = m.get("sender") or {}
                writer.writerow([cid, visitor.get("name", ""), visitor.get("email", ""), m.get("time", ""), sender.get("t", ""), sender.get("n", ""), m.get("msg", "")])


if __name__ == "__main__":
    main()