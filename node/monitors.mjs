// Take SpecStream's monitor output into your own systems. Node 18+, no dependencies.
//
// Signed webhooks: an account webhook (https://specstream.ai/docs/webhooks) posts find.completed, monitor.found and
// collection.records_added events, signed in Specstream-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of
// "<t>.<raw body>"> with the webhook's secret. verify() checks it, and each event's flat_rows become a CSV.
//
// Weekly monitor deliveries: each of the 8 weekly monitors mails a link to its delivery,
// https://specstream.ai/data/order/<order id>?token=<token>. takeDelivery() reads the rows as JSON, keeps only rows
// this receiver has not seen, and writes them to a CSV.
import { createHash, createHmac, timingSafeEqual } from 'node:crypto'
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const SITE = process.env.SPECSTREAM_SITE ?? 'https://specstream.ai'
export const TOLERANCE_SECONDS = 300
export const MONITORS = Object.fromEntries(
  JSON.parse(readFileSync(new URL('../monitors.json', import.meta.url), 'utf8')).map((m) => [m.monitor, m]),
)
const EVENT_ID = /^[A-Za-z0-9_.:-]{1,200}$/

export class DeliveryError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}

// --- signed webhooks ------------------------------------------------------------------------------------------

export function verify(secret, header, raw, now = Date.now() / 1000) {
  const parts = Object.fromEntries((header ?? '').split(',').filter((p) => p.includes('=')).map((p) => [p.slice(0, p.indexOf('=')), p.slice(p.indexOf('=') + 1)]))
  if (!secret || !/^\d+$/.test(parts.t ?? '') || !parts.v1) return false
  if (Math.abs(now - Number(parts.t)) > TOLERANCE_SECONDS) return false
  const expected = createHmac('sha256', secret).update(`${parts.t}.`).update(raw).digest('hex')
  const a = Buffer.from(expected)
  const b = Buffer.from(parts.v1)
  return a.length === b.length && timingSafeEqual(a, b)
}

export function takeEvent(out, eventId, raw) {
  if (!EVENT_ID.test(eventId ?? '')) throw new DeliveryError(400, 'Missing or malformed Specstream-Event-Id.')
  const events = join(out, 'events')
  mkdirSync(events, { recursive: true })
  const seen = join(events, 'seen.txt')
  if (existsSync(seen) && readFileSync(seen, 'utf8').split('\n').includes(eventId)) return { event_id: eventId, duplicate: true }
  let body
  try {
    body = JSON.parse(raw.toString('utf8'))
  } catch {
    throw new DeliveryError(400, 'The body is not JSON.')
  }
  const rows = body.flat_rows ?? []
  const target = join(events, `${eventId.replaceAll(':', '_')}.csv`)
  if (rows.length) writeCsv(target, rows)
  appendFileSync(seen, `${eventId}\n`)
  return { event_id: eventId, event: body.event ?? null, rows: rows.length, part: body.part ?? null, parts: body.parts ?? null, file: rows.length ? target : null, duplicate: false }
}

// --- weekly monitor deliveries ----------------------------------------------------------------------------------

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

// Only links to the SpecStream site are read, so the receiver never fetches an address someone else chose.
export function orderOf(text) {
  const host = escapeRe(new URL(SITE).host)
  const found = new RegExp(`https?://${host}/data/order/(rlo_[0-9a-f]{24})\\?token=([A-Za-z0-9_-]{20,100})`).exec(text ?? '')
  if (!found) throw new DeliveryError(422, 'Send the delivery link from the mail: https://specstream.ai/data/order/<id>?token=...')
  return { orderId: found[1], token: found[2] }
}

export const downloadUrl = (orderId, token, format = 'json') =>
  `${SITE}/v1/data/lists/orders/${orderId}/download?${new URLSearchParams({ token, format })}`

export async function fetchRows(orderId, token) {
  const res = await fetch(downloadUrl(orderId, token), { headers: { 'User-Agent': 'specstream-monitor-receiver/1.0' } })
  const body = await res.json().catch(() => null)
  if (!res.ok) throw new DeliveryError(res.status >= 500 ? 502 : res.status, `The download answered ${res.status}: ${body?.error?.message ?? res.statusText}`)
  if (!Array.isArray(body)) throw new DeliveryError(502, 'The download did not return rows.')
  return body
}

// A row's identity is all its cells: several rows (a sanctions list, a permits portal) share one Source.
export function rowKey(row) {
  const cells = Object.fromEntries(Object.entries(row).filter(([k]) => !k.startsWith('_')).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
  return createHash('sha256').update(JSON.stringify(cells)).digest('hex')
}

const csvCell = (v) => {
  const s = v === null || v === undefined ? '' : String(v)
  return /[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s
}

export function writeCsv(path, rows) {
  const columns = [...new Set(rows.flatMap((r) => Object.keys(r)))]
  writeFileSync(path, [columns.map(csvCell).join(','), ...rows.map((r) => columns.map((c) => csvCell(r[c])).join(','))].join('\r\n') + '\r\n')
}

export function summary(monitor, row) {
  const headline = row[monitor.headline_column ?? ''] ?? Object.values(row).find((v) => v !== null && v !== '') ?? ''
  const amount = row[monitor.amount_column ?? '']
  const parts = [`${monitor.name}: ${headline}`, ...(amount !== undefined && amount !== null && amount !== '' ? [`${monitor.amount_column} ${amount}`] : [])]
  return parts.join(' · ') + (row.Source ? `\n${row.Source}` : '')
}

export async function forward(url, monitor, rows) {
  for (const row of rows) {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: summary(monitor, row), monitor: monitor.monitor, row }) })
    if (!res.ok) throw new DeliveryError(502, `The forward address answered ${res.status}`)
  }
}

export async function takeDelivery(out, monitorId, text, forwardUrl = '') {
  const monitor = MONITORS[monitorId]
  if (!monitor) throw new DeliveryError(404, `Unknown monitor '${monitorId}'. One of: ${Object.keys(MONITORS).join(', ')}`)
  const { orderId, token } = orderOf(text)
  const rows = await fetchRows(orderId, token)
  const folder = join(out, monitorId)
  mkdirSync(folder, { recursive: true })
  const seenFile = join(folder, 'seen.txt')
  const seen = new Set(existsSync(seenFile) ? readFileSync(seenFile, 'utf8').split('\n') : [])
  const fresh = []
  const keys = []
  for (const row of rows) {
    const key = rowKey(row)
    if (!seen.has(key) && !keys.includes(key)) {
      fresh.push(row)
      keys.push(key)
    }
  }
  const target = join(folder, `${orderId}.csv`)
  if (fresh.length) {
    writeCsv(target, fresh)
    if (forwardUrl) await forward(forwardUrl, monitor, fresh)
  }
  if (keys.length) appendFileSync(seenFile, keys.map((k) => `${k}\n`).join(''))
  return { monitor: monitorId, order_id: orderId, rows: rows.length, new: fresh.length, file: fresh.length ? target : null }
}
