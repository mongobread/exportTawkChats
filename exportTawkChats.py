import csv
import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests

BASE_URL = "https://api.tawk.to/v1"
PROPERTY_ID = "YOUR_PROPERTY_ID"
API_KEY = os.environ["TAWK_API_KEY"]

# Starts Feb 1, 2025 UTC (buffer before earliest chat)
EXPORT_START = datetime(2025, 2, 1, 0, 0, 0, tzinfo=timezone.utc)
EXPORT_END = datetime.now(timezone.utc)

# 30-day windows to reduce API calls; auto-splits down to 1 second if > 50 chats
INITIAL_CHUNK = timedelta(days=30)

# Set to True only if chat.list omits the full messages array
FETCH_VIA_CHAT_GET = False
# Verify exact key name for chat.get in https://docs.tawk.to (e.g. "chatId" or "id")
CHAT_GET_ID_FIELD = "chatId"

session = requests.Session()
session.auth = (API_KEY, "")  # HTTP Basic Auth: API key as username, blank password
session.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json",
})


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
    payload = {
        "propertyId": PROPERTY_ID,
        "size": 50,
        "startDate": iso(start_dt),
        "endDate": iso(end_dt),
    }
    res = api_post("chat.list", payload)
    chats = res.get("data", [])
    total = res.get("total", len(chats))

    # If the window hit the 50-chat cap and can still be divided, bisect it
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
    # 1. Verify credentials once before looping
    me = api_post("agent.me", {})
    print("Authenticated as:", me.get("data"))

    # 2. Walk date range in chunks with recursive splitting
    collected = {}
    cursor = EXPORT_START
    while cursor < EXPORT_END:
        window_end = min(cursor + INITIAL_CHUNK, EXPORT_END)
        fetch_window(cursor, window_end, collected)
        print(f"Scanned {iso(cursor)} -> {iso(window_end)} | Unique chats so far: {len(collected)}")
        cursor = window_end

    # 3. Optionally hydrate full transcripts via chat.get if chat.list only returned summaries
    all_chats = []
    if FETCH_VIA_CHAT_GET:
        for i, chat_id in enumerate(collected, start=1):
            detail = api_post("chat.get", {"propertyId": PROPERTY_ID, CHAT_GET_ID_FIELD: chat_id})
            all_chats.append(detail.get("data", detail))
            if i % 25 == 0:
                print(f"Fetched full transcript {i}/{len(collected)}")
    else:
        all_chats = list(collected.values())

    # 4. Write full JSON archive
    json_path = f"tawk_chats_{PROPERTY_ID}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(all_chats, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(all_chats)} chats to {json_path}")

    # 5. Also write a flattened message-level CSV for spreadsheet review
    csv_path = f"tawk_chats_{PROPERTY_ID}.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["chat_id", "visitor_name", "visitor_email", "msg_time", "sender_type", "sender_name", "message"])
        for chat in all_chats:
            cid = chat.get("id", "")
            visitor = chat.get("visitor") or {}
            v_name = visitor.get("name", "")
            v_email = visitor.get("email", "")
            for m in chat.get("messages", []):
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
    print(f"Saved flattened CSV to {csv_path}")


if __name__ == "__main__":
    main()