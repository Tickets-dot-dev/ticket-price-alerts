"""Offline tests: python -m unittest. No key, no network."""
import os
import sqlite3
import unittest
from unittest import mock

os.environ.setdefault("TICKETS_DEV_KEY", "test")
import alerts  # noqa: E402


def listing(listing_id, quantity=2, price=400, section="110"):
    return {"listingId": listing_id, "section": section, "row": "1", "quantity": quantity,
            "sellableQuantities": str(quantity), "totalPrice": price, "seats": ""}


def snapshot(at, *listings, note=""):
    return {"source": "stubhub", "currency": "USD", "note": note, "sourceUrl": "u",
            "capturedAt": at, "listings": list(listings)}


DROP = {"name": "drop", "sections": ["110"], "tickets_drop_pct": 20}
NEW = {"name": "new", "sections": ["110"], "new_listings": True}
PRICE = {"name": "price", "sections": ["110"], "quantity": 2, "max_price": 390}


class Check(unittest.TestCase):
    def test_missing_once_is_not_gone(self):
        full = [listing(str(i)) for i in range(5)]
        earlier, previous = snapshot("1", *full), snapshot("2", *full)
        now = snapshot("3", *full[:3])  # 2 of 5 missing, but only from this capture
        self.assertEqual(alerts.check(DROP, previous, earlier, now), [])

    def test_missing_twice_is_gone(self):
        full = [listing(str(i)) for i in range(5)]
        earlier, previous = snapshot("1", *full), snapshot("2", *full[:3])
        now = snapshot("3", *full[:3])
        self.assertEqual(len(alerts.check(DROP, previous, earlier, now)), 1)

    def test_different_listings_missing_each_time(self):
        full = [listing(str(i)) for i in range(5)]
        earlier = snapshot("1", *full)
        previous = snapshot("2", *full[1:])
        now = snapshot("3", full[0], *full[2:])
        self.assertEqual(alerts.check(DROP, previous, earlier, now), [])

    def test_relisted_under_new_ids_is_not_a_drop(self):
        earlier = snapshot("1", *[listing(f"old{i}") for i in range(5)])
        previous = snapshot("2", *[listing(f"new{i}") for i in range(5)])
        now = snapshot("3", *[listing(f"new{i}") for i in range(5)])
        self.assertEqual(alerts.check(DROP, previous, earlier, now), [])

    def test_new_listing_needs_absence_from_both(self):
        earlier = snapshot("1", listing("a"), listing("b"))
        previous = snapshot("2", listing("a"))  # b missed once
        now = snapshot("3", listing("a"), listing("b"), listing("c"))
        found = alerts.check(NEW, previous, earlier, now)
        self.assertEqual([key.split("|")[-1] for key, _, _ in found], ["c"])

    def test_price_alerts_once_with_the_cheapest(self):
        now = snapshot("1", listing("a", price=380), listing("b", price=350), listing("c", price=370))
        found = alerts.check(PRICE, None, None, now)
        self.assertEqual([(price, "350.00" in message) for _, price, message in found], [(350, True)])

    def test_price_respects_split_rules(self):
        unsplittable = listing("a", quantity=3, price=300)
        unsplittable["sellableQuantities"] = "1,3"
        now = snapshot("1", unsplittable, listing("b", price=395))
        self.assertEqual(alerts.check(PRICE, None, None, now), [])


class Process(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(alerts.SCHEMA)
        self.rules = mock.patch.object(alerts, "RULES", [PRICE])
        self.rules.start()

    def tearDown(self):
        self.rules.stop()

    def stored(self):
        return self.db.execute("select count(*) from snapshots").fetchone()[0]

    def test_empty_capture_without_note_is_ignored(self):
        alerts.process(self.db, "u", snapshot("1", listing("a")))
        alerts.process(self.db, "u", snapshot("2"))
        self.assertEqual(self.stored(), 1)

    def test_empty_capture_with_note_is_kept(self):
        alerts.process(self.db, "u", snapshot("1", note="Sold out"))
        self.assertEqual(self.stored(), 1)

    def test_failed_send_keeps_baseline_and_retries(self):
        with mock.patch.object(alerts, "notify", return_value=False):
            alerts.process(self.db, "u", snapshot("1", listing("a", price=380)))
        self.assertEqual(self.stored(), 0)
        with mock.patch.object(alerts, "notify", return_value=True) as sent:
            alerts.process(self.db, "u", snapshot("2", listing("a", price=380)))
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(self.stored(), 1)

    def test_keeps_only_the_last_two_snapshots(self):
        with mock.patch.object(alerts, "notify", return_value=True):
            for at in "12345":
                alerts.process(self.db, "u", snapshot(at, listing("a")))
            alerts.process(self.db, "other", snapshot("1", listing("a")))
        kept = self.db.execute(
            "select captured_at from snapshots where event_url = 'u' order by id").fetchall()
        self.assertEqual([r[0] for r in kept], ["4", "5"])
        self.assertEqual(self.stored(), 3)

    def test_price_alert_repeats_only_when_lower(self):
        with mock.patch.object(alerts, "notify", return_value=True) as sent:
            for at, price in (("1", 385), ("2", 385), ("3", 389), ("4", 380)):
                alerts.process(self.db, "u", snapshot(at, listing("a", price=price)))
        self.assertEqual(sent.call_count, 2)


class Main(unittest.TestCase):
    def test_no_event_urls_stops_with_a_message(self):
        with mock.patch.object(alerts, "EVENT_URLS", []), \
                mock.patch.object(alerts, "DB_PATH", ":memory:"):
            with self.assertRaises(SystemExit) as stop:
                alerts.main()
        self.assertIn("EVENT_URLS", str(stop.exception))


class Capture(unittest.TestCase):
    def test_non_retryable_error_raises_without_retry(self):
        response = mock.Mock(ok=False, status_code=400, headers={})
        response.json.return_value = {"error": {"code": "invalid_url", "retryable": False}}
        with mock.patch.object(alerts.requests, "get", return_value=response) as get:
            with self.assertRaises(alerts.CaptureFailed):
                alerts.capture("u")
        self.assertEqual(get.call_count, 1)

    def test_retryable_error_retries_then_raises(self):
        response = mock.Mock(ok=False, status_code=429, headers={"Retry-After": "0"})
        response.json.return_value = {"error": {"code": "rate_limited", "retryable": True}}
        with mock.patch.object(alerts.requests, "get", return_value=response) as get, \
                mock.patch.object(alerts.time, "sleep"):
            with self.assertRaises(alerts.CaptureFailed):
                alerts.capture("u")
        self.assertEqual(get.call_count, 3)


if __name__ == "__main__":
    unittest.main()
