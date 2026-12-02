// node --test node/test.mjs  (Node 18+). Runs offline against the same stand-ins as the Python tests
// (tests/fake_site.py, started with python3), so it needs no key and spends nothing.
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createHmac } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createInterface } from 'node:readline'

const SECRET = 'test-webhook-secret'
let fake, info, receiver, base, out, mod

const sign = (raw, stamp = Math.floor(Date.now() / 1000), secret = SECRET) =>
  `t=${stamp},v1=${createHmac('sha256', secret).update(`${stamp}.`).update(raw).digest('hex')}`
const post = async (path, body, headers) => {
  const res = await fetch(base + path, { method: 'POST', body, headers })
  return [res.status, await res.json()]
}
const csvRows = (path) => readFileSync(path, 'utf8').trim().split('\r\n').slice(1)

before(async () => {
  fake = spawn('python3', [fileURLToPath(new URL('../tests/fake_site.py', import.meta.url))], { stdio: ['pipe', 'pipe', 'inherit'] })
  info = JSON.parse(await new Promise((resolve) => createInterface({ input: fake.stdout }).once('line', resolve)))
  process.env.SPECSTREAM_SITE = info.site
  mod = await import('./monitors.mjs')
  const { createReceiver } = await import('./receiver.mjs')
  out = mkdtempSync(join(tmpdir(), 'receiver-'))
  receiver = createReceiver({ out, env: { SPECSTREAM_WEBHOOK_SECRET: SECRET, INTAKE_TOKEN: 'test-intake-token', FORWARD_URL: info.catch } })
  await new Promise((r) => receiver.listen(0, '127.0.0.1', r))
  base = `http://127.0.0.1:${receiver.address().port}`
})
after(() => {
  receiver.close()
  fake.stdin.end()
  fake.kill()
  rmSync(out, { recursive: true, force: true })
})

const event = (id, extra = {}) => Buffer.from(JSON.stringify({ id, event: 'monitor.found', find_id: 'fnd_1', flat_rows: [{ id: 'fnd_1:ent_1', name: 'Harbor Street Dental', phone: null }], ...extra }))

test('a signed event is saved once', async () => {
  const raw = event('dlv_1')
  const headers = { 'Specstream-Event-Id': 'dlv_1', 'Specstream-Signature': sign(raw) }
  const [status, body] = await post('/specstream/webhook', raw, headers)
  assert.equal(status, 200)
  assert.equal(body.rows, 1)
  assert.deepEqual(csvRows(body.file), ['fnd_1:ent_1,Harbor Street Dental,'])
  const [, again] = await post('/specstream/webhook', raw, headers)
  assert.equal(again.duplicate, true)
})

test('bad, stale and tampered signatures are refused', async () => {
  const raw = event('dlv_2')
  for (const signature of [sign(raw, undefined, 'other'), sign(raw, Math.floor(Date.now() / 1000) - 301), '', 't=abc,v1=00']) {
    assert.equal((await post('/specstream/webhook', raw, { 'Specstream-Event-Id': 'dlv_2', 'Specstream-Signature': signature }))[0], 401)
  }
  assert.equal((await post('/specstream/webhook', Buffer.concat([raw, Buffer.from(' ')]), { 'Specstream-Event-Id': 'dlv_2', 'Specstream-Signature': sign(raw) }))[0], 401)
})

test('two weekly deliveries keep only new rows and forward them', async () => {
  const link1 = `${info.site}/data/order/${info.orders[0]}?token=${info.token}`
  const link2 = `${info.site}/data/order/${info.orders[1]}?token=${info.token}`
  const headers = { 'X-Intake-Token': 'test-intake-token', 'Content-Type': 'text/plain' }
  const [s1, first] = await post('/specstream/deliveries/carriers', `Your delivery is ready: ${link1}`, headers)
  assert.equal(s1, 200)
  assert.deepEqual([first.rows, first.new], [3, 2])
  const [, second] = await post('/specstream/deliveries/carriers', JSON.stringify({ order_link: link2 }), { ...headers, 'Content-Type': 'application/json' })
  assert.deepEqual([second.rows, second.new], [2, 1])
  assert.match(csvRows(second.file)[0], /^Cedar Logistics Inc,/)
  const posted = await (await fetch(info.catch)).json()
  assert.equal(posted.length, 3)
  assert.match(posted[0].text, /^New Trucking Carriers Monitor: Acme Freight LLC · Power units 3/)
})

test('a link elsewhere is never fetched; token and monitor are checked', async () => {
  const headers = { 'X-Intake-Token': 'test-intake-token' }
  assert.equal((await post('/specstream/deliveries/carriers', `https://evil.example/data/order/${info.orders[0]}?token=${info.token}`, headers))[0], 422)
  assert.equal((await post('/specstream/deliveries/carriers', `${info.site}/data/order/${info.orders[0]}?token=${info.token}`, { 'X-Intake-Token': 'wrong' }))[0], 401)
  assert.equal((await post('/specstream/deliveries/nope', `${info.site}/data/order/${info.orders[0]}?token=${info.token}`, headers))[0], 404)
})

test('the row key matches the Python receiver', () => {
  const row = { Name: 'Acme Freight LLC', 'USDOT number': '4123456', 'Power units': null, _id: 'x', Café: 'é' }
  assert.equal(mod.rowKey(row), '623b14e68a2ecf05ea7f11ed35042847de85284276749bc9088861ff79537bb1')
})
