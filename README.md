# Ticket price and inventory alerts

Get a Slack message when tickets for an event drop below your price, when new listings appear in the sections you want, or when inventory in a section falls sharply. It works across StubHub, Vivid Seats, SeatGeek, Ticketmaster and the other marketplaces the [Tickets.dev API](https://tickets.dev/docs) covers.

It's one Python script you run on a schedule. Each run captures every event URL once, compares it with the last two good captures from the same marketplace, and alerts on what matches your rules. Each alert is sent once.

```text
$ python alerts.py --sample
vividseats at 2026-10-14T15:04:38Z: 18 listings, first snapshot: the baseline
vividseats at 2026-10-16T03:04:46Z: 18 listings
  ALERT Pair in section 110 at $390 or less: vividseats section 110 row 36, 2 tickets, 388.00 USD each, all-in
vividseats at 2026-10-17T15:10:41Z: 18 listings
  ALERT Pair in section 110 at $390 or less: vividseats section 110 row 36, 2 tickets, 383.00 USD each, all-in
vividseats at 2026-10-18T15:10:29Z: 17 listings
stubhub at 2026-10-16T05:05:00Z: 9 listings, first snapshot: the baseline
stubhub at 2026-10-16T05:06:51Z: 9 listings
stubhub at 2026-10-16T05:34:58Z: 7 listings
stubhub at 2026-10-16T05:35:00Z: 6 listings
```

`--sample` replays real captures of section 110 for the Eagles at Sphere, Las Vegas, on December 11, 2026. It needs no key and spends no credits.

- **Vivid Seats, October 14 to 18.** The cheapest pair went from $413 to $388, then $383, then back up to $403. It alerts at $388 and again at $383, because an alert repeats only when the price falls further.
- **StubHub, half an hour on October 16.** Section 110 had 25 tickets. Two captures 2 seconds apart returned 20 and 19, each missing different listings. Only one pair was missing from both, so it counts 23 tickets and no 20% drop fires.

## StubHub price alerts

To watch only StubHub, put just the StubHub event page in `EVENT_URLS` and set your target all-in price per ticket:

```python
EVENT_URLS = [
    "https://www.stubhub.com/the-eagles-las-vegas-tickets-12-11-2026/event/161551904",
]
RULES = [
    {"name": "Pair in section 110 at $400 or less", "sections": ["110"], "quantity": 2, "max_price": 400},
    {"name": "Section 110 down 20% or more", "sections": ["110"], "tickets_drop_pct": 20},
]
```

StubHub prices are all-in, with fees included in the price shown, so `max_price` compares what you'd actually pay per ticket, before tax. A listing only matches `quantity` if the seller lets you buy that many: 3 tickets that sell as 1 or 3 never match a pair.

## SeatGeek, Ticketmaster and other marketplaces

Add each marketplace's URL for the same show. Each one is compared only with itself, since listing ids belong to the marketplace.

- **SeatGeek** and **Ticketmaster** itemize fees. `max_price` uses `totalPrice`, the all-in price per ticket, so it's the same comparison as StubHub.
- **Vivid Seats** sometimes relists under new listing ids. Price alerts aren't affected, but `new_listings` alerts can be noisy there.
- **Ticketmaster** can hold its price while inventory falls. On this show, its cheapest pair in the capture stayed at $396.33 from October 14 to 18 while its listing count went from 58 to 48. A `tickets_drop_pct` rule catches that, and a price rule doesn't.

TickPick, Gametime and Viagogo work the same way.

## Run it

Python 3 with `requests`. Tested on Python 3.14.

```bash
pip install -r requirements.txt
python alerts.py --sample                  # try it, offline
python -m unittest                         # offline tests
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

- **`EVENT_URLS`:** one event page per marketplace. Get them from `sources[].url` of `GET /v1/events`, which is never billed. It starts empty, and a live run stops until you set it.
- **`RULES`:** each rule filters listings by `sections`, `rows` and `quantity`, then fires on one of three triggers:
  - `max_price`: the cheapest matching listing is at or below this all-in price per ticket. One alert per rule and marketplace, and again only if the price falls further.
  - `new_listings`: a listing that wasn't in either of the last two captures.
  - `tickets_drop_pct`: total tickets matching the filters fell by at least this percent. A listing counts as gone once it's missing from two captures in a row.

## Deploy on Railway

`railway.json` runs it as a cron job every 15 minutes: one pass, then exit. Add a volume mounted at `/data`, then set these variables:

| Variable | Value |
|---|---|
| `TICKETS_DEV_KEY` | Your `tk_live_` key |
| `EVENT_URLS` | Event URLs, comma-separated or one per line |
| `RULES_JSON` | The rules as JSON, e.g. `[{"name": "Pair at $400 or less", "quantity": 2, "max_price": 400}]` |
| `ALERTS_DB` | `/data/alerts.db`, so each run compares with the last one |
| `SLACK_WEBHOOK_URL` | Optional: without it, alerts go to the deploy logs |

Without `RULES_JSON`, it uses the rules at the top of `alerts.py`. `EVENT_URLS` must be set one way or the other.

## What it gets right

- **Removed listings aren't sales.** A listing can disappear because it sold, was delisted or was repriced into another section. The capture can't tell which, and the alert says so.
- **One incomplete capture doesn't fire an alert.** Two captures minutes apart don't always return exactly the same listings. A listing counts as gone only when it's missing from two captures in a row, and as new only when it wasn't in either of the last two.
- **Failed and empty captures don't count as changes.** A failed capture stores nothing. An empty capture with no notice (no "sold out" or "canceled") looks like a partial page, so the old baseline is kept.
- **Retries are deliberate.** It retries only errors the API marks `retryable` (such as 429), honouring `Retry-After`.
- **Nothing is lost when Slack fails.** If a message fails to send, the baseline isn't advanced, so the next run finds the change again and retries it.
- **The database stays small.** Only the last two good snapshots per event URL are kept, since they're all a run compares with. A capture can be 300 KB.
- **Listings are matched within one marketplace,** by the marketplace's own listing id, or by section, row and seats where it publishes none.

## What it costs

Each URL in `EVENT_URLS` is one capture per run. Three URLs every 15 minutes is 288 captures a day: US$14.40 a day on Starter (US$0.050 each), or US$1.44 at High Volume (US$0.005 each). Prices as listed on [tickets.dev/pricing](https://tickets.dev/pricing) on 2026-10-16. Run less often, or watch fewer marketplaces, to spend less.

## More

- [API docs](https://tickets.dev/docs): every field in a capture, and the error codes
- Marketplace APIs: [StubHub](https://tickets.dev/stubhub-api) · [Vivid Seats](https://tickets.dev/vivid-seats-api) · [SeatGeek](https://tickets.dev/seatgeek-api) · [Ticketmaster](https://tickets.dev/ticketmaster-api)
- [Ticket price comparison](https://github.com/Tickets-dot-dev/ticket-price-comparison-app): the companion example, which compares one event's listings across marketplaces
