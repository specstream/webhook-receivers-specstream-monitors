from __future__ import annotations

import csv
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tests"))

import fake_site  # noqa: E402

SITE, SITE_URL = fake_site.start(fake_site.Site)
CATCH, CATCH_URL = fake_site.start(fake_site.Catch)
import specstream_monitors as sm  # noqa: E402

sm.SITE = SITE_URL
import receiver  # noqa: E402

SECRET = "test-webhook-secret"
LINK_1 = f"{SITE_URL}/data/order/{fake_site.ORDER_1}?token={fake_site.TOKEN}"
LINK_2 = f"{SITE_URL}/data/order/{fake_site.ORDER_2}?token={fake_site.TOKEN}"


def sign(body: bytes, stamp: int | None = None, secret: str = SECRET) -> str:
    stamp = int(time.time()) if stamp is None else stamp
    return f"t={stamp},v1=" + hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()


def read_csv(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class ReceiverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = receiver.serve(0)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        import threading

        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, SITE, CATCH):
            server.shutdown()
            server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        receiver.Receiver.out = Path(self.tmp.name)
        os.environ.update(SPECSTREAM_WEBHOOK_SECRET=SECRET, INTAKE_TOKEN="test-intake-token", QUIET="1", FORWARD_URL="")
        fake_site.Site.fetched.clear()
        fake_site.Catch.posted.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, path, body: bytes, headers: dict) -> tuple[int, dict]:
        request = urllib.request.Request(self.url + path, data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    # --- signed webhooks

    def event(self, event_id="dlv_1", **extra):
        body = {"id": event_id, "event": "monitor.found", "find_id": "fnd_1", "new_ids": ["ent_1"], "changed_ids": [],
                "records": [], "flat_rows": [{"id": "fnd_1:ent_1", "name": "Harbor Street Dental", "phone": None,
                                              "source_url": "https://harborstreetdental.example/about"}], **extra}
        return json.dumps(body, separators=(",", ":"), sort_keys=True).encode()

    def test_signed_event_is_saved_once(self):
        raw = self.event()
        headers = {"Content-Type": "application/json", "Specstream-Event-Id": "dlv_1", "Specstream-Signature": sign(raw)}
        status, body = self.post("/specstream/webhook", raw, headers)
        self.assertEqual((status, body["rows"], body["duplicate"]), (200, 1, False))
        self.assertEqual(read_csv(body["file"])[0], {"id": "fnd_1:ent_1", "name": "Harbor Street Dental", "phone": "",
                                                     "source_url": "https://harborstreetdental.example/about"})
        status, again = self.post("/specstream/webhook", raw, headers)
        self.assertEqual((status, again["duplicate"]), (200, True))

    def test_parts_each_saved(self):
        for n in (1, 2):
            raw = self.event(f"dlv_9.{n}", part=n, parts=2)
            status, body = self.post("/specstream/webhook", raw, {"Specstream-Event-Id": f"dlv_9.{n}", "Specstream-Signature": sign(raw)})
            self.assertEqual((status, body["part"], body["parts"]), (200, n, 2))

    def test_bad_stale_or_missing_signatures_are_refused(self):
        raw = self.event()
        for signature in (sign(raw, secret="other"), sign(raw, stamp=int(time.time()) - 301), "", "t=abc,v1=00", "v1=" + "0" * 64):
            status, _ = self.post("/specstream/webhook", raw, {"Specstream-Event-Id": "dlv_1", "Specstream-Signature": signature})
            self.assertEqual(status, 401, signature)
        status, _ = self.post("/specstream/webhook", raw + b" ", {"Specstream-Event-Id": "dlv_1", "Specstream-Signature": sign(raw)})
        self.assertEqual(status, 401)  # the signature covers the raw bytes

    def test_event_without_id_or_json(self):
        raw = b"not json"
        self.assertEqual(self.post("/specstream/webhook", raw, {"Specstream-Event-Id": "dlv_2", "Specstream-Signature": sign(raw)})[0], 400)
        raw = self.event()
        self.assertEqual(self.post("/specstream/webhook", raw, {"Specstream-Signature": sign(raw)})[0], 400)

    def test_no_secret_set(self):
        os.environ["SPECSTREAM_WEBHOOK_SECRET"] = ""
        raw = self.event()
        self.assertEqual(self.post("/specstream/webhook", raw, {"Specstream-Event-Id": "dlv_1", "Specstream-Signature": sign(raw)})[0], 503)

    # --- weekly deliveries

    def intake(self, monitor, body: bytes, content_type="text/plain", token="test-intake-token"):
        return self.post(f"/specstream/deliveries/{monitor}", body, {"Content-Type": content_type, "X-Intake-Token": token})

    def test_two_weeks_keep_only_new_rows_and_forward_them(self):
        os.environ["FORWARD_URL"] = CATCH_URL
        mail = f"Your weekly New Trucking Carriers Monitor delivery is ready.\nOpen it: {LINK_1}\nThanks".encode()
        status, first = self.intake("carriers", mail)
        self.assertEqual((status, first["rows"], first["new"]), (200, 3, 2))
        self.assertEqual([r["Legal name"] for r in read_csv(first["file"])], ["Acme Freight LLC", "Blue Line Hauling"])
        status, second = self.intake("carriers", json.dumps({"order_link": LINK_2}).encode(), "application/json")
        self.assertEqual((status, second["rows"], second["new"]), (200, 2, 1))
        self.assertEqual(read_csv(second["file"])[0]["Legal name"], "Cedar Logistics Inc")
        self.assertEqual(len(fake_site.Catch.posted), 3)
        self.assertEqual(fake_site.Catch.posted[0]["monitor"], "carriers")
        self.assertTrue(fake_site.Catch.posted[0]["text"].startswith("New Trucking Carriers Monitor: Acme Freight LLC · Power units 3"))
        self.assertTrue(all("format=json" in f for f in fake_site.Site.fetched))

    def test_a_link_elsewhere_is_never_fetched(self):
        for text in (f"https://evil.example/data/order/{fake_site.ORDER_1}?token={fake_site.TOKEN}",
                     f"{SITE_URL}/v1/account/keys?token={fake_site.TOKEN}", "no link at all"):
            self.assertEqual(self.intake("carriers", text.encode())[0], 422)
        self.assertEqual(fake_site.Site.fetched, [])

    def test_intake_token_and_monitor_name(self):
        self.assertEqual(self.intake("carriers", LINK_1.encode(), token="wrong")[0], 401)
        self.assertEqual(self.intake("not-a-monitor", LINK_1.encode())[0], 404)
        os.environ["INTAKE_TOKEN"] = ""
        self.assertEqual(self.intake("carriers", LINK_1.encode(), token="")[0], 503)

    def test_expired_link(self):
        status, body = self.intake("carriers", f"{SITE_URL}/data/order/{'rlo_' + 'c' * 24}?token={fake_site.TOKEN}".encode())
        self.assertEqual(status, 404)
        self.assertIn("isn't available", body["error"])

    def test_all_eight_monitors_are_named(self):
        self.assertEqual(sorted(sm.MONITORS), ["carriers", "fda", "form-d", "permits", "sanctions", "subprocessors", "tech-stack", "tenders"])
        with urllib.request.urlopen(self.url + "/healthz") as reply:
            self.assertEqual(len(json.load(reply)["monitors"]), 8)

    def test_row_key_matches_the_node_receiver(self):
        row = {"Name": "Acme Freight LLC", "USDOT number": "4123456", "Power units": None, "_id": "x", "Café": "é"}
        self.assertEqual(sm.row_key(row), "623b14e68a2ecf05ea7f11ed35042847de85284276749bc9088861ff79537bb1")


if __name__ == "__main__":
    unittest.main()
