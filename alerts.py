"""Ticket price and inventory alerts, one pass per run.

    python alerts.py           # capture, compare with the last snapshot, notify
    python alerts.py --sample  # replay made-up sample snapshots: no key, no credits

Run it on a schedule. Each pass captures every URL in EVENT_URLS once,
compares each capture with the last good one from the same marketplace, and
posts what matches RULES to Slack (or prints it, without SLACK_WEBHOOK_URL).
"""
import json
import os
import sqlite3
import sys
import time

import requests

# One show on each marketplace, from the sources[].url of /v1/events. This
# example is the Eagles at Sphere, Las Vegas, on December 11, 2026.
EVENT_URLS = [
    "https://www.stubhub.com/the-eagles-las-vegas-tickets-12-11-2026/event/161551904",
    "https://www.vividseats.com/the-eagles-tickets-las-vegas-sphere-at-the-venetian-resort-12-11-2026--concerts-adult-contemporary/production/7256971",
    "https://seatgeek.com/eagles-tickets/las-vegas-nevada-sphere-2026-12-11-8-30-pm/concert/18355052",
]

# A listing must pass every filter in a rule (sections, rows, quantity), then
# the rule's trigger decides whether to alert. Leave a filter out to match any.
RULES = [
    {"name": "Pair in section 110 at $420 or less",
     "sections": ["110"], "quantity": 2, "max_price": 420},
    {"name": "New listing in section 110",
     "sections": ["110"], "new_listings": True},
    {"name": "Section 110 tickets down 25% or more",
     "sections": ["110"], "tickets_drop_pct": 25},
]

SAMPLE = "--sample" in sys.argv
API_KEY = "" if SAMPLE else os.environ["TICKETS_DEV_KEY"]
SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")

# On a host like Railway, set these instead of editing the lists above:
# EVENT_URLS, one URL per line or comma-separated; RULES_JSON, the rules as a
# JSON list; ALERTS_DB, where to keep the database (on a persistent volume).
if os.environ.get("EVENT_URLS"):
    EVENT_URLS = [u.strip() for u in os.environ["EVENT_URLS"].replace(",", "\n").splitlines() if u.strip()]
if os.environ.get("RULES_JSON"):
    RULES = json.loads(os.environ["RULES_JSON"])
DB_PATH = os.environ.get("ALERTS_DB", "alerts.db")

SCHEMA = """
create table if not exists snapshots (
  id integer primary key,
  event_url text not null,
  captured_at text not null,
  body text not null
);
create table if not exists sent (
  key text primary key,
  price real,
  sent_at text not null
);
"""


class CaptureFailed(Exception):
    pass


def capture(url):
    """One capture, retrying what the API marks as retryable: 429 rate_limited
    and the capture failures that are ours, not yours."""
    wait = 0
    for attempt in range(3):
        time.sleep(wait)
        try:
            response = requests.get(
                "https://api.tickets.dev/v1/capture",
                params={"url": url},
                headers={"x-api-key": API_KEY},
                timeout=120,
            )
        except requests.RequestException as error:
            failure, wait = type(error).__name__, 10
            continue
        if response.ok:
            return response.json()
        try:
            error = response.json()["error"]
        except (ValueError, KeyError):
            error = {"code": f"HTTP {response.status_code}"}
        if not error.get("retryable"):
            raise CaptureFailed(error["code"])
        retry_after = response.headers.get("Retry-After", "")
        failure, wait = error["code"], int(retry_after) if retry_after.isdigit() else 10
    raise CaptureFailed(failure)


def listing_key(listing):
    """Listing ids are the marketplace's own: unique within one marketplace,
    so only compare a marketplace with itself. Where a marketplace publishes
    no id, fall back to where the seats are, which is approximate."""
    if listing["listingId"]:
        return listing["listingId"]
    return "|".join([listing["section"], listing["row"],
                     listing["seats"] or str(listing["totalPrice"])])


def sellable(listing):
    quantities = listing["sellableQuantities"].replace(" ", "").split(",")
    return {int(q) for q in quantities if q.isdigit()} or {listing["quantity"]}


def matches(rule, listing):
    folded = lambda values: {v.strip().casefold() for v in values}
    if "sections" in rule and listing["section"].strip().casefold() not in folded(rule["sections"]):
        return False
    if "rows" in rule and listing["row"].strip().casefold() not in folded(rule["rows"]):
        return False
    if "quantity" in rule and rule["quantity"] not in sellable(listing):
        return False
    return True


def price_of(listing):
    """All-in per ticket, or None when the capture didn't have one."""
    price = listing["totalPrice"]
    return price if isinstance(price, (int, float)) and price > 0 else None


def describe(listing, snapshot):
    price = price_of(listing)
    amount = f"{price:,.2f} {snapshot['currency']} each, all-in" if price else "no price"
    return (f"{snapshot['source']} section {listing['section']} row {listing['row']}, "
            f"{listing['quantity']} tickets, {amount}")


def check(rule, previous, snapshot):
    """Alerts for one rule, as (dedupe key, price, message)."""
    now = [l for l in snapshot["listings"] if matches(rule, l)]
    scope = f"{rule['name']}|{snapshot['source']}"
    found = []
    if "max_price" in rule:
        for listing in now:
            price = price_of(listing)
            if price and price <= rule["max_price"]:
                found.append((f"{scope}|{listing_key(listing)}", price,
                              f"{rule['name']}: {describe(listing, snapshot)}"))
    if previous is None:
        return found  # the first snapshot is the baseline: nothing to diff yet
    before = {listing_key(l): l for l in previous["listings"] if matches(rule, l)}
    if rule.get("new_listings"):
        for listing in now:
            if listing_key(listing) not in before:
                found.append((f"{scope}|{listing_key(listing)}", None,
                              f"{rule['name']}: {describe(listing, snapshot)}"))
    if "tickets_drop_pct" in rule:
        old = sum(l["quantity"] for l in before.values())
        new = sum(l["quantity"] for l in now)
        if old and (old - new) * 100 / old >= rule["tickets_drop_pct"]:
            found.append((f"{scope}|{snapshot['capturedAt']}", None,
                          f"{rule['name']}: {snapshot['source']} went from {old} to "
                          f"{new} tickets between {previous['capturedAt']} and "
                          f"{snapshot['capturedAt']}. Sold, delisted or repriced: "
                          "the listings don't say which."))
    return found


def already_sent(db, key, price):
    row = db.execute("select price from sent where key = ?", (key,)).fetchone()
    if row is None:
        return False
    # A price alert repeats only when the price falls below the last one sent.
    return price is None or row[0] is None or price >= row[0]


def notify(message, url):
    if SAMPLE or not SLACK_WEBHOOK_URL:
        print(f"  ALERT {message}")
        return True
    response = requests.post(
        SLACK_WEBHOOK_URL, json={"text": f"{message}\n{url}"}, timeout=10
    )
    return response.ok


def process(db, url, snapshot):
    """Compare one capture with the last good one and send what's new."""
    if not snapshot["listings"] and not snapshot["note"]:
        # No listings and no notice saying why (sold out, canceled, not on
        # sale) looks like a partial page, not a sell-out. Keep the old
        # baseline and let the next capture decide.
        print(f"{snapshot['source']}: empty capture, ignored")
        return
    row = db.execute(
        "select body from snapshots where event_url = ? order by id desc limit 1",
        (url,),
    ).fetchone()
    previous = json.loads(row[0]) if row else None
    print(f"{snapshot['source']} at {snapshot['capturedAt']}: "
          f"{len(snapshot['listings'])} listings"
          + ("" if previous else ", first snapshot: the baseline"))

    delivered = True
    for rule in RULES:
        for key, price, message in check(rule, previous, snapshot):
            if already_sent(db, key, price):
                continue
            if notify(message, snapshot["sourceUrl"]):
                db.execute(
                    "insert into sent (key, price, sent_at) values (?, ?, datetime()) "
                    "on conflict (key) do update set price = excluded.price, "
                    "sent_at = excluded.sent_at",
                    (key, price),
                )
                db.commit()
            else:
                delivered = False
    if not delivered:
        # Keep the old baseline so the next run finds the same changes and
        # retries what didn't send. What did send is in the sent table already.
        print("  some alerts failed to send, will retry next run")
        return
    db.execute(
        "insert into snapshots (event_url, captured_at, body) values (?, ?, ?)",
        (url, snapshot["capturedAt"], json.dumps(snapshot)),
    )
    db.commit()


def main():
    db = sqlite3.connect(":memory:" if SAMPLE else DB_PATH)
    db.executescript(SCHEMA)
    if SAMPLE:
        for snapshot in sample_runs():
            if snapshot is None:
                print("stubhub: capture failed, will retry next run")
            else:
                process(db, snapshot["sourceUrl"], snapshot)
        return
    for url in EVENT_URLS:
        try:
            snapshot = capture(url)
        except CaptureFailed as error:
            # Not an empty snapshot: nothing is stored and nothing "disappears".
            print(f"capture failed, will retry next run: {url} ({error})")
            continue
        process(db, url, snapshot)


def sample_runs():
    """Five passes over one marketplace. Made-up listings in the snapshot
    schema, trimmed to the fields this script reads."""
    def listing(listing_id, section, row, quantity, price, sellable_quantities=""):
        return {"listingId": listing_id, "section": section, "row": row,
                "quantity": quantity, "totalPrice": price, "seats": "",
                "sellableQuantities": sellable_quantities or str(quantity)}

    def snapshot(time_utc, listings, note=""):
        return {"source": "stubhub", "currency": "USD", "note": note,
                "sourceUrl": "https://www.stubhub.com/sample/event/1",
                "capturedAt": f"2026-12-01T{time_utc}:00Z", "listings": listings}

    a, b = listing("A", "110", "33", 2, 455), listing("B", "110", "36", 2, 414)
    c, d = listing("C", "409", "3", 3, 451, "1,3"), listing("D", "110", "12", 4, 398, "2,4")
    return [
        snapshot("12:00", [a, b, c]),                       # baseline
        snapshot("13:00", [dict(a, totalPrice=409), b, d]),  # A drops, C gone, D new
        None,                                               # failed capture
        snapshot("15:00", []),                              # empty, no note
        snapshot("16:00", [dict(a, totalPrice=409), d]),     # B gone
    ]


if __name__ == "__main__":
    main()
