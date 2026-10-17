# Ticket price and inventory alerts

Get a Slack message when tickets for an event drop below your price, when new listings appear in the sections you want, or when inventory in a section falls sharply. It works across StubHub, Vivid Seats, SeatGeek, Ticketmaster and the other marketplaces the [Tickets.dev API](https://tickets.dev/docs) covers.

It's one Python script you run on a schedule. Each run captures every event URL once, compares it with the last good capture from the same marketplace, and alerts on what matches your rules. Each alert is sent once.

```text
$ python alerts.py --sample
stubhub at 2026-12-01T12:00:00Z: 3 listings, first snapshot: the baseline
  ALERT Pair in section 110 at $420 or less: stubhub section 110 row 36, 2 tickets, 414.00 USD each, all-in
stubhub at 2026-12-01T13:00:00Z: 3 listings
  ALERT Pair in section 110 at $420 or less: stubhub section 110 row 33, 2 tickets, 409.00 USD each, all-in
  ALERT Pair in section 110 at $420 or less: stubhub section 110 row 12, 4 tickets, 398.00 USD each, all-in
  ALERT New listing in section 110: stubhub section 110 row 12, 4 tickets, 398.00 USD each, all-in
stubhub: capture failed, will retry next run
stubhub: empty capture, ignored
stubhub at 2026-12-01T16:00:00Z: 2 listings
  ALERT Section 110 tickets down 25% or more: stubhub went from 8 to 6 tickets between 2026-12-01T13:00:00Z and 2026-12-01T16:00:00Z. Sold, delisted or repriced: the listings don't say which.
```

`--sample` replays five made-up snapshots: a baseline, a price drop with a new listing, a failed capture, an empty capture and a sell-down. It needs no key and spends no credits.

## StubHub price alerts

To watch only StubHub, put just the StubHub event page in `EVENT_URLS` and set your target all-in price per ticket:

```python
EVENT_URLS = [
    "https://www.stubhub.com/the-eagles-las-vegas-tickets-12-11-2026/event/161551904",
]
RULES = [
    {"name": "Pair under $420 on StubHub", "quantity": 2, "max_price": 420},
    {"name": "New StubHub listing in section 110", "sections": ["110"], "new_listings": True},
]
```

StubHub prices are all-in already, with fees included in the price shown. So `max_price` compares what you'd actually pay per ticket, before tax. The same works for Ticketmaster, SeatGeek, Vivid Seats, TickPick, Gametime and Viagogo: add their URLs for the same show, and each marketplace is compared with itself.

## Run it

Python 3 with `requests`. Tested on Python 3.14.

```bash
pip install -r requirements.txt
python alerts.py --sample                  # try it, offline
export TICKETS_DEV_KEY=tk_live_...         # your key, from tickets.dev/pricing
export SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...   # optional; without it alerts print
python alerts.py
```

Then put it on a schedule, on a machine that keeps `alerts.db` between runs:

```cron
*/15 * * * * cd /srv/ticket-alerts && TICKETS_DEV_KEY=tk_live_... SLACK_WEBHOOK_URL=https://hooks.slack.com/services/... python alerts.py >> alerts.log 2>&1
```

## Set what to watch

Edit two lists at the top of `alerts.py`:

- **`EVENT_URLS`:** one event page per marketplace. Get them from `sources[].url` of `GET /v1/events`, which is never billed.
- **`RULES`:** each rule filters listings by `sections`, `rows` and `quantity`, then fires on one of three triggers:
  - `max_price`: an all-in price per ticket at or below this. It alerts again only if the price falls further.
  - `new_listings`: a listing that wasn't in the last capture.
  - `tickets_drop_pct`: total tickets matching the filters fell by at least this percent since the last capture.

## Deploy on Railway

`railway.json` runs it as a cron job every 15 minutes: one pass, then exit. Add a volume mounted at `/data`, then set these variables:

| Variable | Value |
|---|---|
| `TICKETS_DEV_KEY` | Your `tk_live_` key (the sandbox only returns fixed samples) |
| `EVENT_URLS` | Event URLs, comma-separated or one per line |
| `RULES_JSON` | The rules as JSON, e.g. `[{"name": "Pair at $420 or less", "quantity": 2, "max_price": 420}]` |
| `ALERTS_DB` | `/data/alerts.db`, so each run compares with the last one |
| `SLACK_WEBHOOK_URL` | Optional: without it, alerts go to the deploy logs |

Without `EVENT_URLS` and `RULES_JSON`, it uses the lists at the top of `alerts.py`.

## What it gets right

- **Removed listings aren't sales.** A listing can disappear because it sold, was delisted or was repriced into another section. The capture can't tell which, and the alert says so.
- **Failed and empty captures don't count as changes.** A failed capture stores nothing. An empty capture with no notice (no "sold out" or "canceled") looks like a partial page, so the old baseline is kept.
- **Retries are deliberate.** It retries only errors the API marks `retryable` (such as 429), honouring `Retry-After`.
- **Nothing is lost when Slack fails.** If a message fails to send, the baseline isn't advanced, so the next run finds the change again and retries it.
- **Listings are matched within one marketplace,** by the marketplace's own listing id, or by section, row and seats where it publishes none.

## What it costs

Each URL in `EVENT_URLS` is one capture per run. Three URLs every 15 minutes is 288 captures a day: US$14.40 a day on Starter (US$0.050 each), or US$1.44 at High Volume (US$0.005 each). Prices as listed on [tickets.dev/pricing](https://tickets.dev/pricing) on 2026-10-16. Run less often, or watch fewer marketplaces, to spend less.

## More

- [API docs](https://tickets.dev/docs): every field in a capture, and the error codes
- Marketplace APIs: [StubHub](https://tickets.dev/stubhub-api) · [Vivid Seats](https://tickets.dev/vivid-seats-api) · [SeatGeek](https://tickets.dev/seatgeek-api) · [Ticketmaster](https://tickets.dev/ticketmaster-api)
- [Ticket price comparison](https://github.com/Tickets-dot-dev/ticket-price-comparison-app): the companion example, which compares one event's listings across marketplaces
