# Receivers for SpecStream's monitors: signed webhooks and the 8 weekly feeds, in Python and Node

Small servers that take what [SpecStream](https://specstream.ai/monitoring?src=gh-monitor-receivers)'s monitors find and file it in your own systems as CSV, row by row, each row with its official source. One Python file and one Node file, with no dependencies, and the same two routes in each:

| Route | What arrives | What the receiver does |
|---|---|---|
| `POST /specstream/webhook` | Signed account webhooks: `find.completed`, `monitor.found` for your scheduled searches, `collection.records_added` | Checks `Specstream-Signature` against the raw body, refuses anything older than 5 minutes, skips a repeated `Specstream-Event-Id`, and writes the event's `flat_rows` to `out/events/<id>.csv`. A large event comes in parts, each saved on its own. |
| `POST /specstream/deliveries/<monitor>` | The link in a weekly monitor's delivery mail, or the whole mail as text, from a mail rule in Zapier, n8n, Make or Gmail | Reads that week's rows as JSON from the delivery link, keeps only rows this receiver has not seen, writes them to `out/<monitor>/<order id>.csv` and, with `FORWARD_URL`, posts each new row to your endpoint. |

## The 8 weekly monitors

| Monitor | `<monitor>` | Sample lists, rows on December 2, 2026 | Price a month |
|---|---|---|---|
| [SEC Form D Feed](https://specstream.ai/sec-form-d-feed) | `form-d` | Form D filings, 45,530 | $199 one state or industry, $499 all US |
| [FDA Monitor](https://specstream.ai/fda-monitor) | `fda` | 510(k), De Novo and PMA clearances 11,085; warning letters 1,330; recalls 21,973 | $199 one specialty panel or product code, $499 all of it |
| [Public Tenders Monitor](https://specstream.ai/tenders-monitor) | `tenders` | Open tenders from TED, Find a Tender and Contracts Finder, 28,513 | $199 one country or CPV sector, $499 all of Europe and the UK |
| [Sanctions Monitor](https://specstream.ai/sanctions-monitor) | `sanctions` | EU 1,247; UK 2,254; OFAC 11,671 | $199 one authority, $499 all three |
| [Tech Stack Monitor](https://specstream.ai/tech-stack-monitor) | `tech-stack` | Companies by technology, 7,171 domains | $199 one technology, $499 all of them |
| [Subprocessor Monitor](https://specstream.ai/subprocessor-monitor) | `subprocessors` | Company and vendor pairs from published sub-processor lists, 73,153 | $299 one vendor, $699 up to 5 vendors, $1,500 the full graph |
| [Permits Monitor](https://specstream.ai/permits-monitor) | `permits` | Building permits 160,570; commercial permits of $250K and more 49,107 | $499 one metro, $1,500 commercial across every metro, $3,000 every city and class |
| [New Trucking Carriers Monitor](https://specstream.ai/carriers-monitor) | `carriers` | Carriers FMCSA registered in the last 30 days, 10,761 | $199 one state, $499 all US |

Each monitor is paid monthly by card on its page and canceled anytime. Every week it mails a link to that week's new rows, `https://specstream.ai/data/order/<order id>?token=<token>`, readable as CSV and JSON, and as Excel up to its row limit. [`monitors.json`](monitors.json) lists each monitor's page, its feed, its sample lists and its prices.

## Run

```bash
git clone https://github.com/specstream/webhook-receivers-specstream-monitors
cd webhook-receivers-specstream-monitors
export SPECSTREAM_WEBHOOK_SECRET=the_secret_your_webhook_was_given     # for /specstream/webhook
export INTAKE_TOKEN=a_long_random_token                               # for /specstream/deliveries/<monitor>
export FORWARD_URL=https://hooks.zapier.com/hooks/catch/...            # optional
python python/receiver.py          # or: node node/receiver.mjs      (port 8080, or PORT)
```

Put it behind HTTPS (a reverse proxy, a tunnel or your platform's router): SpecStream posts webhooks to public HTTPS addresses only. Make the webhook once:

```bash
curl https://api.specstream.ai/v1/account/webhooks \
  -H "Authorization: Bearer $SPECSTREAM_API_KEY" -H "Content-Type: application/json" \
  -d '{"url": "https://your.host/specstream/webhook", "events": ["monitor.found", "find.completed"]}'
```

The reply holds the webhook's `secret`; set it as `SPECSTREAM_WEBHOOK_SECRET`. Webhook docs: [specstream.ai/docs/webhooks](https://specstream.ai/docs/webhooks).

## Take each weekly delivery

Point a mail rule at the receiver: when a delivery mail arrives, post its text (or just the link) with your token.

```bash
curl https://your.host/specstream/deliveries/carriers \
  -H "X-Intake-Token: $INTAKE_TOKEN" -H "Content-Type: application/json" \
  -d '{"order_link": "https://specstream.ai/data/order/rlo_...?token=..."}'
```

```json
{"monitor": "carriers", "order_id": "rlo_...", "rows": 3, "new": 2, "file": "out/carriers/rlo_....csv"}
```

The receiver fetches only links to `https://specstream.ai/data/order/...`, so it is never an open proxy for an address someone else chose. A row's identity is all of its cells, since several rows (a sanctions list, a permits portal) can share one source page; the Python and Node receivers hash a row the same way. With `FORWARD_URL` set, each new row goes out as `{"text", "monitor", "row"}`: `text` is one line such as `New Trucking Carriers Monitor: Acme Freight LLC · Power units 3` and its source.

## Test

```bash
python -m unittest discover -s tests -v
node --test node/test.mjs
python check_live.py
```

The tests run offline against local stand-ins for the SpecStream site and your endpoint: two weekly deliveries that overlap, null and empty cells, a repeated row, a signed event and its retry, parts, a wrong, stale or tampered signature, a link to another host, a wrong token and an expired link. `check_live.py` reads each monitor's page, feed and sample lists live, with no key and no spend:

```
SEC Form D Feed: page 200, feed 200
   /data/form-d: 45,530 rows, 24 columns, updated 2026-11-30
...
New Trucking Carriers Monitor: page 200, feed 200
   /data/carriers/new: 10,761 rows, 20 columns, updated 2026-11-19
Delivery download route: answers 404 for a link that is not valid, as the receiver expects.
```

## More

* Every monitor and feed: [specstream.ai/monitoring](https://specstream.ai/monitoring)
* The datasets behind them: [specstream.ai/data](https://specstream.ai/data)
* Prices: [specstream.ai/pricing](https://specstream.ai/pricing), and the [Monthly Pro Pass](https://specstream.ai/v1/billing/credit-plans/checkout?plan=starter) at $49 a month: 5,000 ready list rows a month and $49 of API credit

## Related data and plans

* Side by side: [SerpApi alternative](https://specstream.ai/alternatives/serpapi), [Exa alternative](https://specstream.ai/alternatives/exa), [Tavily alternative](https://specstream.ai/alternatives/tavily), [Firecrawl alternative](https://specstream.ai/alternatives/firecrawl)
* Open samples with DOIs: [SpecStream tools](https://zenodo.org/records/23904369) and [Open Web Authority 100K](https://zenodo.org/records/24798026)
* API reference, quickstarts and the MCP server: [specstream.ai/docs](https://specstream.ai/docs)
* Every request ready to run in Postman: [SpecStream API collection](https://www.postman.com/specstream-9463290/specstream/collection/b1o0cmn/specstream-api)
* Ready datasets searched in plain words: [dataset finder](https://specstream.ai/tools/dataset-finder)
* Current offers: [specstream.ai/deals](https://specstream.ai/deals)
* Monthly plans: Starter $49, Growth $199 and Scale $499, each fee paid back as API credit; Enterprise from $2,500 a month. Every new account starts with $2 of credit, no card: [specstream.ai/pricing](https://specstream.ai/pricing)

## License

MIT
