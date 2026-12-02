"""A receiver for SpecStream's signed webhooks and its 8 weekly monitor deliveries. Standard library only.

    SPECSTREAM_WEBHOOK_SECRET=... INTAKE_TOKEN=... python python/receiver.py      # port 8080, or PORT

    POST /specstream/webhook                  signed account webhooks (find.completed, monitor.found, ...)
    POST /specstream/deliveries/<monitor>     a delivery link, or the whole delivery mail, with X-Intake-Token
    GET  /healthz

Put it behind HTTPS (a reverse proxy, a tunnel or your platform's router): SpecStream posts webhooks to public
HTTPS addresses only.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import specstream_monitors as sm  # noqa: E402

LARGEST_BODY = 1_000_000  # a webhook part is at most 90 KB; a pasted mail is far less than this


class Receiver(BaseHTTPRequestHandler):
    out = Path(os.environ.get("OUT_DIR", "out"))

    def log_message(self, fmt, *args):
        if os.environ.get("QUIET") != "1":
            super().log_message(fmt, *args)

    def reply(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def raw_body(self) -> bytes | None:
        size = int(self.headers.get("Content-Length") or 0)
        if size > LARGEST_BODY:
            self.reply(413, {"error": "Body too large."})
            return None
        return self.rfile.read(size)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, {"ok": True, "monitors": list(sm.MONITORS)})
        self.reply(404, {"error": "Not found."})

    def do_POST(self):
        raw = self.raw_body()
        if raw is None:
            return
        try:
            if self.path == "/specstream/webhook":
                return self.webhook(raw)
            if self.path.startswith("/specstream/deliveries/"):
                return self.delivery(self.path.rsplit("/", 1)[-1], raw)
            self.reply(404, {"error": "Not found."})
        except sm.DeliveryError as error:
            self.reply(error.status, {"error": str(error)})

    def webhook(self, raw: bytes) -> None:
        secret = os.environ.get("SPECSTREAM_WEBHOOK_SECRET", "")
        if not secret:
            return self.reply(503, {"error": "Set SPECSTREAM_WEBHOOK_SECRET, the secret SpecStream gave when the webhook was made."})
        if not sm.verify(secret, self.headers.get("Specstream-Signature", ""), raw):
            return self.reply(401, {"error": "Bad or old signature."})
        self.reply(200, sm.take_event(self.out, self.headers.get("Specstream-Event-Id", ""), raw))

    def delivery(self, monitor: str, raw: bytes) -> None:
        token = os.environ.get("INTAKE_TOKEN", "")
        if not token:
            return self.reply(503, {"error": "Set INTAKE_TOKEN to take deliveries."})
        if not hmac.compare_digest(self.headers.get("X-Intake-Token", "").encode(), token.encode()):
            return self.reply(401, {"error": "Send X-Intake-Token."})
        text = raw.decode("utf-8", "replace")
        if "json" in (self.headers.get("Content-Type") or ""):
            try:
                text = str(json.loads(text).get("order_link") or "")
            except (ValueError, AttributeError):
                return self.reply(400, {"error": 'Send {"order_link": "..."} or the mail as text.'})
        self.reply(200, sm.take_delivery(self.out, monitor, text, os.environ.get("FORWARD_URL", "")))


def serve(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("0.0.0.0", port), Receiver)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"Listening on :{port}. Monitors: {', '.join(sm.MONITORS)}")
    serve(port).serve_forever()
