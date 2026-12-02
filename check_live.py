"""Check the 8 monitors live, with no key and no spend: each monitor's page and feed, each sample list's size and
columns (the columns its weekly delivery carries), and the delivery download route.

    python check_live.py
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "python"))
import specstream_monitors as sm  # noqa: E402

API = "https://api.specstream.ai"


def get(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "specstream-monitor-receiver/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            body = reply.read()
            return reply.status, body
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


for monitor in sm.MONITORS.values():
    page, _ = get(monitor["page"])
    feeds, _ = get(monitor["feeds"])
    assert page == 200 and feeds == 200, (monitor["monitor"], page, feeds)
    print(f"{monitor['name']}: page {page}, feed {feeds}")
    for path in monitor["samples"]:
        status, body = get(f"{API}/v1/data/lists?{urllib.parse.urlencode({'page': path})}")
        info = json.loads(body)
        assert status == 200, (path, status, info)
        columns = info["columns"]
        for key in ("headline_column", "amount_column"):
            if monitor.get(key) and path == monitor["samples"][0]:
                assert monitor[key] in columns, (monitor["monitor"], key, columns)
        print(f"   {path}: {info['rows']:,} rows, {len(columns)} columns, updated {info.get('updated')}")
        time.sleep(0.5)

status, body = get(sm.download_url("rlo_" + "0" * 24, "not-a-real-token"))
assert status == 404, (status, body[:200])
print(f"Delivery download route: answers {status} for a link that is not valid, as the receiver expects.")
