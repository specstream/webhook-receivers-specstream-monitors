"""Local stand-ins, so the tests run offline and spend nothing: one for the SpecStream site's delivery downloads,
one for the endpoint new rows are forwarded to. The Node tests start this same file.

Two weekly deliveries of the carriers monitor overlap by one row; cells are null or empty as real deliveries can be."""
from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ORDER_1, ORDER_2 = "rlo_" + "a" * 24, "rlo_" + "b" * 24
TOKEN = "t0ken_" + "x" * 37
ROW_A = {"Legal name": "Acme Freight LLC", "USDOT number": "4123456", "State": "TX", "Power units": "3", "Email": None,
         "Source": "https://safer.fmcsa.dot.gov/query.asp?query_param=USDOT&query_string=4123456"}
ROW_B = {"Legal name": "Blue Line Hauling", "USDOT number": "4123457", "State": "OH", "Power units": "", "Email": "",
         "Source": "https://safer.fmcsa.dot.gov/query.asp?query_param=USDOT&query_string=4123457"}
ROW_C = {"Legal name": "Cedar Logistics Inc", "USDOT number": "4123458", "State": "GA", "Power units": "12", "Email": None,
         "Source": "https://safer.fmcsa.dot.gov/query.asp?query_param=USDOT&query_string=4123458"}
DELIVERIES = {ORDER_1: [ROW_A, ROW_B, dict(ROW_A)], ORDER_2: [ROW_B, ROW_C]}


class Site(BaseHTTPRequestHandler):
    fetched: list[str] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        Site.fetched.append(self.path)
        parts = url.path.split("/")
        if len(parts) == 7 and parts[1:5] == ["v1", "data", "lists", "orders"] and parts[6] == "download":
            order = parts[5]
            if order in DELIVERIES and q.get("token") == TOKEN and q.get("format") == "json":
                return self.send(200, DELIVERIES[order])
            return self.send(404, {"error": {"code": "not_found", "message": "This order isn't available."}})
        self.send(404, {"error": {"code": "not_found", "message": "Not found"}})

    def send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Catch(BaseHTTPRequestHandler):
    """Your endpoint, a Zapier or n8n catch hook: it records each forwarded row."""
    posted: list[dict] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        Catch.posted.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        raw = json.dumps(Catch.posted).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start(handler) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


if __name__ == "__main__":  # for the Node tests: print both addresses, then serve until stdin closes
    _, site = start(Site)
    _, catch = start(Catch)
    print(json.dumps({"site": site, "catch": catch, "orders": [ORDER_1, ORDER_2], "token": TOKEN}), flush=True)
    sys.stdin.read()
