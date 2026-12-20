import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { PassThrough } from 'node:stream'
import { setImmediate } from 'node:timers/promises'
import { test } from 'node:test'
import { join, resolve } from 'node:path'
import { Script } from 'node:vm'
import { adapters, jobs, planRows, report, runGuard, runSerial } from './ram-day-proof.mjs'

const runId = '123456-123'
const plan = planRows(jobs.map(job => ({...job, commit: job.pin ?? 'a'.repeat(40)})), runId)
const success = row => ({code: 0, shots: row.required.map(name => name + '.png')})
const ignore = () => {}

test('the next guarded capture waits for close, including late browser output after exit', async () => {
  const started = []
  let active = 0
  let current
  function launch(exe, args, options) {
    assert.equal(exe, 'cmd.exe')
    assert.match(args.at(-1), /^hx check -- node tools\/ram-day-proof\.mjs --capture /)
    assert.equal(active, 0, 'two browser owners overlapped')
    active++
    const child = Object.assign(new EventEmitter(), {stdout: new PassThrough(), stderr: new PassThrough()})
    child.once('close', () => active--)
    current = child
    started.push(options.env.RAM_DAY_CAPTURE)
    return child
  }
  const done = runSerial(plan, async row => {
    const result = await runGuard(row.command.split(' '), runId + '-' + row.id, launch)
    return {...success(row), ...result}
  }, ignore)
  for (let i = 0; i < plan.length; i++) {
    await setImmediate()
    assert.equal(started.length, i + 1)
    assert.equal(active, 1)
    current.emit('exit', 0)
    await setImmediate()
    assert.equal(started.length, i + 1)
    current.emit('close', 0, null)
  }
  const rows = await done
  assert.equal(active, 0)
  assert.deepEqual(started, ['fencewalk', 'bowl', 'plum', 'cockpit', 'planner', 'projects'].map(name => runId + '-' + name))
  assert(rows.every(row => row.status === 'pass'))
  assert.match(rows[4].productCommand, /v2\/capture\.cjs/)
  assert.match(rows[5].productCommand, /projects-matrix\.spec\.ts.*--workers=1/)
})

test('the first failure stops the queue, retaining partial evidence and the escaped error', async () => {
  const started = [], updates = []
  const rows = await runSerial(plan, async row => {
    started.push(row.id)
    if (row.id === 'plum') return {code: 1, shots: ['bowl-reveal.png'], log: 'Miss <script>alert("x")</script> & stop'}
    return success(row)
  }, current => updates.push(current.map(row => row.status)))
  assert.deepEqual(started, ['fencewalk', 'bowl', 'plum'])
  assert.deepEqual(updates.at(-1), ['pass', 'pass', 'fail', 'not run', 'not run', 'not run'])
  assert(updates.every(update => update.filter(status => status === 'running').length <= 1))
  const html = report(rows, runId)
  assert.match(html, /2 passed · 1 failed · 3 not run/)
  assert.match(html, /123456-123\/plum\/shots\/bowl-reveal.png/)
  assert.match(html, /Miss &lt;script&gt;.*&amp; stop/)
  assert(!html.includes('<script>'))
  assert(html.includes(rows[2].commit) && html.includes(rows[2].command))
  assert(!html.includes('cockpit/shots/'))
})

test('an empty capture, a guard refusal and a launch error all stop before the second item', async () => {
  for (const [result, message] of [
    [{code: 0, shots: []}, /Missing screenshots/],
    [{code: 1, log: 'memory floor'}, /memory floor/],
    [new Error('spawn failed'), /spawn failed/]
  ]) {
    let calls = 0
    const rows = await runSerial(plan, async () => {
      calls++
      if (result instanceof Error) throw result
      return result
    }, ignore)
    assert.equal(calls, 1)
    assert.match(rows[0].error, message)
    assert.equal(rows[0].status, 'fail')
    assert(rows.slice(1).every(row => row.status === 'not run'))
  }
})

test('solo planner screenshots alone cannot satisfy the two-client proof', async () => {
  const rows = await runSerial(plan.slice(4), async row => ({
    ...success(row), shots: success(row).shots.filter(name => !name.includes('shared'))
  }), ignore)
  assert.match(rows[0].error, /alex-shared, sam-shared/)
  assert.equal(rows[1].status, 'not run')
})

test('the staged Edge launcher gets an absolute private profile and rejects a headed replacement', () => {
  const work = resolve('.artifacts/ram-day/123-45/fencewalk')
  const sources = {
    'capture.cjs': "require('./edge.cjs')",
    'edge.cjs': [
      "const dir=path.resolve('.artifacts',ref);",
      "const profile=path.join(dir,'profile');",
      "spawn('edge',['--headless=new','--user-data-dir='+profile]);"
    ].join('\n')
  }
  const input = file => sources[file]
  const [job] = jobs
  const code = adapters(job, work, input).get(job.launcher)
  const launches = []
  new Script(code).runInNewContext({path: {join}, spawn: (_, args) => launches.push([...args])})
  assert.deepEqual(launches, [['--headless=new', '--user-data-dir=' + join(work, 'shots', 'profile')]])
  sources['edge.cjs'] = sources['edge.cjs'].replace('--headless=new', '--no-first-run')
  assert.throws(() => adapters(job, work, input), /headless/)
})

test('matrix proof requires the isolated worker and a named persistent headless profile', () => {
  const job = jobs.at(-1)
  const work = resolve('.artifacts/ram-day/123-45/projects')
  const sources = {
    [job.script]: "import { test } from '../playwright.config.js'",
    'e2e/support/worker-server-fixture.ts': "mkdtempSync(join(e2eDir, 'worker-'))",
    'e2e/support/worker-server.mjs': [
      'mkdirSync(dataDir, { recursive: true });',
      "app.listen({ host: '127.0.0.1', port: appPort ?? 0 })",
      '    appPort = bound.port;'
    ].join('\n'),
    'playwright.config.ts': [
      "  globalSetup: './e2e/support/global-setup.ts',",
      '  questlogSeed: [undefined,',
      '      await context.addCookies(['
    ].join('\n')
  }
  const input = file => sources[file]
  const edits = adapters(job, work, input)
  const config = edits.get('playwright.config.ts')
  assert(!config.includes('globalSetup'))
  assert(config.includes('launchPersistentContext(' + JSON.stringify(join(work, 'shots', 'profile'))))
  assert(config.includes('headless: true'))
  assert(config.includes("origin.port === '4180'"))
  assert(config.includes('route.abort()'))
  assert(!edits.has(job.script), 'the matrix spec must run unchanged')
  assert(edits.get('e2e/support/worker-server.mjs').includes('Invalid scratch directory'))
  sources['e2e/support/worker-server-fixture.ts'] = 'useDefaultSave()'
  assert.throws(() => adapters(job, work, input))
})
