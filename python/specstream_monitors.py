"""Take SpecStream's monitor output into your own systems. Standard library only, Python 3.9+.

Two ways in, as SpecStream sends them:

* Signed webhooks. An account webhook (https://specstream.ai/docs/webhooks) posts find.completed, monitor.found and
  collection.records_added events, signed in Specstream-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of
  "<t>.<raw body>"> with the webhook's secret. verify() checks it, and each event's flat_rows become a CSV.
* Weekly monitor deliveries. Each of the 8 weekly monitors mails a link to its delivery,
  https://specstream.ai/data/order/<order id>?token=<token>. Hand that link (or the whole mail text) to
  take_delivery(): it reads the rows as JSON, keeps only rows this receiver has not seen, and writes them to a CSV.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SITE = os.environ.get("SPECSTREAM_SITE", "https://specstream.ai")
TOLERANCE_SECONDS = 300
MONITORS = {m["monitor"]: m for m in json.loads((Path(__file__).resolve().parents[1] / "monitors.json").read_text())}
EVENT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")


class DeliveryError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# --- signed webhooks ---------------------------------------------------------------------------------------------

def verify(secret: str, header: str, raw: bytes, now: float | None = None) -> bool:
    """True when Specstream-Signature is the webhook secret's HMAC of the raw body, made in the last 5 minutes."""
    parts = dict(p.split("=", 1) for p in (header or "").split(",") if "=" in p)
    stamp, given = parts.get("t", ""), parts.get("v1", "")
    if not secret or not stamp.isdigit() or not given:
        return False
    if abs((now if now is not None else time.time()) - int(stamp)) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, given)


def take_event(out: Path, event_id: str, raw: bytes) -> dict:
    """Save one verified event once. A repeated Specstream-Event-Id (a retry) is skipped; a large event comes in
    parts, each with its own id, and each part is saved on its own."""
    if not EVENT_ID.match(event_id or ""):
        raise DeliveryError(400, "Missing or malformed Specstream-Event-Id.")
    events = out / "events"
    events.mkdir(parents=True, exist_ok=True)
    seen = events / "seen.txt"
    if seen.exists() and event_id in seen.read_text().split():
        return {"event_id": event_id, "duplicate": True}
    try:
        body = json.loads(raw)
    except ValueError:
        raise DeliveryError(400, "The body is not JSON.") from None
    rows = body.get("flat_rows") or []
    target = events / f"{event_id.replace(':', '_')}.csv"
    if rows:
        write_csv(target, rows)
    with seen.open("a") as handle:
        handle.write(event_id + "\n")
    return {"event_id": event_id, "event": body.get("event"), "rows": len(rows), "part": body.get("part"),
            "parts": body.get("parts"), "file": str(target) if rows else None, "duplicate": False}


# --- weekly monitor deliveries -----------------------------------------------------------------------------------

def order_of(text: str) -> tuple[str, str]:
    """The order id and token from a delivery link, or from a whole mail that holds one. Only links to the
    SpecStream site are read, so the receiver never fetches an address someone else chose."""
    host = re.escape(urllib.parse.urlsplit(SITE).netloc)
    found = re.search(rf"https?://{host}/data/order/(rlo_[0-9a-f]{{24}})\?token=([A-Za-z0-9_-]{{20,100}})", text or "")
    if not found:
        raise DeliveryError(422, "Send the delivery link from the mail: https://specstream.ai/data/order/<id>?token=...")
    return found.group(1), found.group(2)


def download_url(order_id: str, token: str, fmt: str = "json") -> str:
    query = urllib.parse.urlencode({"token": token, "format": fmt})
    return f"{SITE}/v1/data/lists/orders/{order_id}/download?{query}"


def fetch_rows(order_id: str, token: str) -> list[dict]:
    request = urllib.request.Request(download_url(order_id, token), headers={"User-Agent": "specstream-monitor-receiver/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:
            rows = json.load(reply)
    except urllib.error.HTTPError as error:
        try:
            message = (json.load(error).get("error") or {}).get("message") or error.reason
        except ValueError:
            message = error.reason
        finally:
            error.close()
        raise DeliveryError(502 if error.code >= 500 else error.code, f"The download answered {error.code}: {message}") from None
    if not isinstance(rows, list):
        raise DeliveryError(502, "The download did not return rows.")
    return rows


def row_key(row: dict) -> str:
    """A row's identity is all its cells: several rows (a sanctions list, a permits portal) share one Source."""
    cells = {k: v for k, v in row.items() if not str(k).startswith("_")}
    # Compact JSON with sorted keys, the same bytes node/monitors.mjs hashes, so both receivers agree on a row.
    return hashlib.sha256(json.dumps(cells, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def write_csv(path: Path, rows: list[dict]) -> None:
    columns = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows({k: "" if v is None else v for k, v in r.items()} for r in rows)


def summary(monitor: dict, row: dict) -> str:
    """One line for a chat or a CRM note: the row's headline, its amount when the monitor has one, its source."""
    headline = row.get(monitor.get("headline_column") or "") or next((v for v in row.values() if v not in (None, "")), "")
    amount = row.get(monitor.get("amount_column") or "")
    parts = [f"{monitor['name']}: {headline}"] + ([f"{monitor['amount_column']} {amount}"] if amount not in (None, "") else [])
    return " · ".join(str(p) for p in parts) + (f"\n{row['Source']}" if row.get("Source") else "")


def forward(url: str, monitor: dict, rows: list[dict]) -> None:
    """Post each new row to your endpoint (a Zapier or n8n catch hook, a CRM, your own app) as {text, monitor, row}."""
    for row in rows:
        body = json.dumps({"text": summary(monitor, row), "monitor": monitor["monitor"], "row": row}).encode()
        request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30):
            pass


def take_delivery(out: Path, monitor_id: str, text: str, forward_url: str = "") -> dict:
    """Read one weekly delivery, keep the rows never seen before, write them to out/<monitor>/<order id>.csv."""
    monitor = MONITORS.get(monitor_id)
    if monitor is None:
        raise DeliveryError(404, f"Unknown monitor {monitor_id!r}. One of: {', '.join(MONITORS)}")
    order_id, token = order_of(text)
    rows = fetch_rows(order_id, token)
    folder = out / monitor_id
    folder.mkdir(parents=True, exist_ok=True)
    seen_file = folder / "seen.txt"
    seen = set(seen_file.read_text().split()) if seen_file.exists() else set()
    new, keys = [], []
    for row in rows:
        key = row_key(row)
        if key not in seen and key not in keys:
            new.append(row)
            keys.append(key)
    target = folder / f"{order_id}.csv"
    if new:
        write_csv(target, new)
        if forward_url:
            forward(forward_url, monitor, new)
    with seen_file.open("a") as handle:
        handle.writelines(k + "\n" for k in keys)
    return {"monitor": monitor_id, "order_id": order_id, "rows": len(rows), "new": len(new),
            "file": str(target) if new else None}
