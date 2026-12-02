// A receiver for SpecStream's signed webhooks and its 8 weekly monitor deliveries. Node 18+, no dependencies.
//
//   SPECSTREAM_WEBHOOK_SECRET=... INTAKE_TOKEN=... node node/receiver.mjs      # port 8080, or PORT
//
//   POST /specstream/webhook                  signed account webhooks (find.completed, monitor.found, ...)
//   POST /specstream/deliveries/<monitor>     a delivery link, or the whole delivery mail, with X-Intake-Token
//   GET  /healthz
//
// Put it behind HTTPS: SpecStream posts webhooks to public HTTPS addresses only.
import http from 'node:http'
import { timingSafeEqual } from 'node:crypto'
import { DeliveryError, MONITORS, takeDelivery, takeEvent, verify } from './monitors.mjs'

const LARGEST_BODY = 1_000_000

const same = (a, b) => {
  const x = Buffer.from(a ?? '')
  const y = Buffer.from(b ?? '')
  return x.length === y.length && timingSafeEqual(x, y)
}

export function createReceiver({ out = process.env.OUT_DIR ?? 'out', env = process.env } = {}) {
  return http.createServer(async (req, res) => {
    const send = (status, body) => {
      res.writeHead(status, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify(body))
    }
    if (req.method === 'GET' && req.url === '/healthz') return send(200, { ok: true, monitors: Object.keys(MONITORS) })
    if (req.method !== 'POST') return send(404, { error: 'Not found.' })
    const chunks = []
    let size = 0
    for await (const chunk of req) {
      size += chunk.length
      if (size > LARGEST_BODY) return send(413, { error: 'Body too large.' })
      chunks.push(chunk)
    }
    const raw = Buffer.concat(chunks)
    try {
      if (req.url === '/specstream/webhook') {
        if (!env.SPECSTREAM_WEBHOOK_SECRET) return send(503, { error: 'Set SPECSTREAM_WEBHOOK_SECRET, the secret SpecStream gave when the webhook was made.' })
        if (!verify(env.SPECSTREAM_WEBHOOK_SECRET, req.headers['specstream-signature'], raw)) return send(401, { error: 'Bad or old signature.' })
        return send(200, takeEvent(out, req.headers['specstream-event-id'], raw))
      }
      if (req.url.startsWith('/specstream/deliveries/')) {
        if (!env.INTAKE_TOKEN) return send(503, { error: 'Set INTAKE_TOKEN to take deliveries.' })
        if (!same(req.headers['x-intake-token'], env.INTAKE_TOKEN)) return send(401, { error: 'Send X-Intake-Token.' })
        let text = raw.toString('utf8')
        if ((req.headers['content-type'] ?? '').includes('json')) {
          try {
            text = String(JSON.parse(text).order_link ?? '')
          } catch {
            return send(400, { error: 'Send {"order_link": "..."} or the mail as text.' })
          }
        }
        return send(200, await takeDelivery(out, req.url.split('/').pop(), text, env.FORWARD_URL ?? ''))
      }
      send(404, { error: 'Not found.' })
    } catch (error) {
      if (error instanceof DeliveryError) return send(error.status, { error: error.message })
      send(500, { error: 'The receiver failed on this request.' })
    }
  })
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const port = Number(process.env.PORT ?? 8080)
  createReceiver().listen(port, () => console.log(`Listening on :${port}. Monitors: ${Object.keys(MONITORS).join(', ')}`))
}
