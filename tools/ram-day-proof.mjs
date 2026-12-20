// Run from the Herdr checkout with node tools/ram-day-proof.mjs [--dry-run].
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { copyFileSync, cpSync, existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, writeFileSync } from 'node:fs'
import { basename, delimiter, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'
import { pathToFileURL } from 'node:url'
import { Script } from 'node:vm'

const root = resolve(import.meta.dirname, '..')
const output = join(root, '.artifacts', 'ram-day')
const home = 'C:/Users/caspe'
const projects = home + '/Documents/Projects/'
const edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const jotarium = projects + 'todo-rpg'
const python = projects + 'algo-trading/research-platform/.venv/Scripts/python.exe'
const prices = projects + 'algo-trading/research-platform/data/trading_platform.duckdb'
const ledger = '.artifacts/Q-2195/comparison/history.sqlite'
const engine = 'slices/threejs'
const kintsugi = {
  repo: home + '/.worktrees/chill-game/astra-threejs',
  pin: '66f504a303a9c166e6ee10dfbb6cf49851d0e4ad',
  scope: [engine],
  needs: ['mend.html', 'mend.js', 'main.js', 'finish.js', 'plum-dish.js', 'public/joins.json',
    'public/Bowl_Shards.fbx', 'public/Workbench.fbx', 'node_modules/vite/package.json',
    'node_modules/three/package.json', 'physics/node_modules/@dimforge/rapier3d-compat/package.json']
    .map(name => engine + '/' + name),
  modules: [engine + '/node_modules', engine + '/physics/node_modules']
}
const matrix = 'e2e/projects-matrix.spec.ts'
const fixture = 'playwright.config.ts'
const worker = 'e2e/support/worker-server.mjs'
const workerFixture = 'e2e/support/worker-server-fixture.ts'
const matrixFiles = [matrix, fixture, worker, workerFixture, 'e2e/support/e2e-workers.ts',
  'scripts/release/silent.mjs', 'scripts/e2e-lock.mjs', 'tsconfig.json', 'tsconfig.server.json',
  'tsconfig.web.json', 'index.html', 'package.json', 'package-lock.json']
export const jobs = [
  {
    id: 'fencewalk', title: 'Fencewalk', refs: 'Q-2265',
    repo: projects + 'Exploration/i159-window-runner/fencewalk-v1',
    pin: '3cf9a345bcfed6cefc1ed9de556d04e04e6c83e3',
    script: 'capture.cjs', launcher: 'edge.cjs', scope: ['.'],
    needs: ['index.html', 'check-screen.cjs', 'ride.js', 'window.svg', 'window.js', 'scene.js'],
    shots: ['window', 'road', 'stop', 'bridge', 'coast-finish', 'practice', 'lift', 'crossing', 'miss', 'two-gusts', 'link', 'home']
  },
  {
    ...kintsugi, id: 'bowl', title: 'Kintsugi · Bowl', refs: 'Q-2251',
    script: engine + '/test-finish.mjs', shots: ['bench', 'lacquer0', 'fill0', 'gold0', 'reveal']
  },
  {
    ...kintsugi, id: 'plum', title: 'Kintsugi · Plum dish', refs: 'Q-2274',
    script: engine + '/capture-round10.mjs', shots: ['bowl-reveal', 'plum-tray', 'plum-target', 'plum-reveal', 'plum-turn']
  },
  {
    id: 'cockpit', title: 'Trading cockpit', refs: 'Q-2195 · Q-2264',
    repo: projects + 'algo-trading/cockpit', pin: 'd061e4b6ed906cc876400df6dd90b080cc836fc2',
    script: 'capture.cjs', launcher: 'edge.cjs', scope: ['*.py', '*.cjs', 'web'],
    needs: ['cockpit.py', 'source.py', 'walkforward.py', 'web/index.html', 'web/app.js', python, prices, ledger],
    shots: ['leaderboard', 'annual-results', 'comparison', 'trade', 'refresh']
  },
  {
    id: 'planner', title: 'Our Saturday · Solo and shared', refs: 'Q-2252 · Q-2267',
    repo: projects + 'couple-planner', pin: '143029e1eb50cac3da95c734ca628ce9050880c0',
    script: 'v2/capture.cjs', launcher: 'v2/edge.cjs', scope: ['v2', 'server.cjs'],
    needs: ['server.cjs', 'v2/index.html', 'v2/app.js', 'v2/merge.js', 'v2/sync.js', jotarium + '/node_modules/playwright-core/index.js'],
    shots: ['phone-invitation', 'phone-planned', 'phone-handwriting', 'phone-front', 'desktop', 'sam-offline', 'alex-shared', 'sam-shared']
  },
  {
    id: 'projects', title: 'Jotarium · Projects matrix', refs: 'Q-1963',
    repo: home + '/.worktrees/todo-rpg/Q-2278', pin: '409e89f5aab4a70201300aa5b37689bcb99d6e90',
    script: matrix, modules: ['node_modules'],
    scope: [...matrixFiles, 'src', 'public', ...['gear', 'badges', 'ui', 'locations', 'frames', 'avatar',
      'outfits', 'creatures', 'placeholders'].map(dir => 'art/' + dir)],
    needs: [...matrixFiles, 'src/web/main.tsx', 'src/server/app.ts', 'src/server/db/migrations',
      'node_modules/@playwright/test/cli.js', 'node_modules/playwright-core/index.js',
      'node_modules/better-sqlite3/build/Release/better_sqlite3.node', 'node_modules/typescript/bin/tsc',
      'node_modules/vite/package.json', 'node_modules/@vitejs/plugin-react/package.json'],
    shots: ['projects-matrix']
  }
]

const read = file => readFileSync(file, 'utf8')
function git(repo, ...args) {
  return execFileSync('git', ['--no-optional-locks', '-C', repo, ...args], {
    encoding: 'utf8', windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']
  }).trimEnd()
}

function checkedPath(base, name) {
  const file = resolve(base, name)
  const rel = relative(realpathSync(base), realpathSync(file))
  assert(rel && !isAbsolute(rel) && !rel.startsWith('..' + sep) && rel !== '..', 'Outside source tree: ' + file)
  return file
}

function replaceOnce(source, pattern, replacement) {
  const parts = source.split(pattern)
  assert.equal(parts.length, 2, 'Expected one capture hook: ' + pattern)
  return parts.join(replacement)
}

export function inspectJob(job, expected = job.pin) {
  const commit = git(job.repo, 'rev-parse', '--verify', 'HEAD^{commit}')
  assert.match(commit, /^[a-f0-9]{40}$/)
  if (expected) assert.equal(commit, expected, job.title + ' revision changed: ' + commit)
  const changed = git(job.repo, 'diff', '--name-only', 'HEAD', '--', ...job.scope)
  assert(!changed, 'Uncommitted capture inputs: ' + changed)
  const files = git(job.repo, 'ls-files', '-z', '--', ...job.scope).split('\0').filter(Boolean)
  assert(files.includes(job.script), 'Missing tracked capture ' + job.script)
  for (const file of files) {
    assert(!/(^|\/)\.env(?:\.|$)/i.test(file), 'Environment files cannot be staged')
    assert(lstatSync(checkedPath(job.repo, file)).isFile(), 'Expected regular file: ' + file)
  }
  for (const file of [job.script, job.launcher, ...job.needs].filter(Boolean)) {
    const path = resolve(job.repo, file)
    assert(existsSync(path), 'Missing ' + path)
    if (!isAbsolute(file) && !file.includes('node_modules/') && file !== ledger && lstatSync(path).isFile())
      assert(files.includes(file), 'Untracked input: ' + path)
  }
  for (const dir of job.modules ?? []) assert(lstatSync(checkedPath(job.repo, dir)).isDirectory())
  const edits = adapters(job, resolve(output, 'preview', job.id))
  for (const [name, code] of edits) {
    assert(files.includes(name), 'Untracked adapter target ' + name)
    if (name.endsWith('.cjs')) new Script(code, {filename: name})
  }
  return {commit, files}
}

export function preflight() {
  const errors = []
  if (!existsSync(edge)) errors.push('Missing Edge: ' + edge)
  if (!process.env.PATH.split(delimiter).some(dir => ['hx.cmd', 'hx.exe'].some(f => existsSync(join(dir, f)))))
    errors.push('Missing hx on PATH')
  if (Number(process.versions.node.split('.')[0]) < 22) errors.push('Use Node 22 or later')
  const plan = jobs.map(job => {
    try {
      return {...job, commit: inspectJob(job).commit}
    } catch (error) {
      errors.push(job.title + ' · ' + error.message)
      return {...job, problem: error.message}
    }
  })
  return {errors, plan}
}

// Injected in the staged Edge helper after the original phone and desktop checks.
// Connect to the browser that capture.cjs already owns, keeping both people in one profile.
async function provePair(port, dir, playwright) {
  const {listen, weekend} = require('../server.cjs')
  const store = weekend()
  const server = listen(store, 0)
  await require('node:events').once(server, 'listening')
  try {
    const browser = await require(playwright).chromium.connectOverCDP('http://127.0.0.1:' + port)
    const [context] = browser.contexts()
    const base = 'http://127.0.0.1:' + server.address().port
    const alex = await context.newPage()
    const sam = await context.newPage()
    for (const [page, name] of [[alex, 'Alex'], [sam, 'Sam']]) {
      await page.setViewportSize({width: 1280, height: 900})
      await page.goto(base + '/?as=' + name)
      await page.waitForFunction(() => document.getElementById('connection').textContent.includes('up to date'))
    }
    await sam.bringToFront()
    await sam.route('**/sync', route => route.abort())
    await sam.waitForFunction(() => document.getElementById('connection').textContent.includes('Offline'))
    await sam.click('[data-face="♥"]')
    await sam.click('[data-do="edit"]')
    await sam.fill('[name="note"]', 'Meet me by the blue kiln.')
    await sam.click('#edit button.primary')
    await sam.waitForFunction(() => document.getElementById('connection').textContent.includes('2 queued'))
    await sam.screenshot({path: dir + '/sam-offline.png', fullPage: true})
    await alex.bringToFront()
    await alex.click('[data-do="accept"]')
    await alex.click('[data-slot="2"]')
    await alex.waitForFunction(() => document.getElementById('connection').textContent.includes('up to date'))
    await sam.bringToFront()
    await sam.unroute('**/sync')
    await sam.waitForFunction(() => current().offer?.from === 'Alex' && current().slot === 1)
    await sam.click('[data-do="accept"]')
    for (const [page, name] of [[alex, 'alex'], [sam, 'sam']]) {
      await page.bringToFront()
      await page.waitForFunction(() => current().slot === 2 && !current().offer &&
        current().reactions.Sam === '♥' && current().notes.Sam === 'Meet me by the blue kiln.' &&
        document.getElementById('connection').textContent.includes('up to date') &&
        document.getElementById('desk').textContent.includes('Meet me by the blue kiln.'))
      await page.screenshot({path: dir + '/' + name + '-shared.png', fullPage: true})
    }
    assert.equal(store.plan.history.length, 5)
    assert.equal(store.plan.cards[0].slot, 2)
    for (const page of [alex, sam]) await page.close()
  } finally {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  }
}

function matrixAdapter(source, dir) {
  // Retain the application's own worker, migration, seed and login fixtures.
  // Replace only the shared build setup, browser ownership and screenshot lifecycle.
  const profile = JSON.stringify(join(dir, 'profile'))
  const shot = JSON.stringify(join(dir, 'projects-matrix.png'))
  let config = replaceOnce(source, /  globalSetup: '.\/e2e\/support\/global-setup.ts',/, '')
  config = replaceOnce(config, '  questlogSeed: [undefined,', [
    '  browser: async ({ playwright }, use) => {',
    '    const profile = await playwright.chromium.launchPersistentContext(' + profile + ', {',
    '      executablePath: ' + JSON.stringify(edge) + ', headless: true,',
    "      args: ['--disable-background-networking', '--disable-sync', '--disable-component-update']",
    '    });',
    '    try { await use(profile.browser()!); } finally { await profile.close(); }',
    '  },',
    '  page: async ({ context }, use) => {',
    '    const page = await context.newPage();',
    '    try { await use(page); } finally {',
    '      await page.screenshot({ path: ' + shot + ', fullPage: true });',
    '    }',
    '  },',
    '  questlogSeed: [undefined,'
  ].join('\n'))
  config = replaceOnce(config, '      await context.addCookies([', [
    '      const origin = new URL(instance.serverUrl);',
    "      if (origin.hostname !== '127.0.0.1' || origin.port === '4180' || !origin.port)",
    "        throw Error('Expected an isolated worker port');",
    "      await context.route('**/*', route => new URL(route.request().url()).origin === origin.origin",
    '        ? route.continue() : route.abort());',
    '      await context.addCookies(['
  ].join('\n'))
  return config
}

export function adapters(job, work, source = file => read(join(job.repo, file))) {
  const dir = join(work, 'shots')
  assert(isAbsolute(dir))
  const edits = new Map()
  if (job.id === 'projects') {
    assert(source(workerFixture).includes("mkdtempSync(join(e2eDir, 'worker-'))"))
    assert(source(worker).includes("listen({ host: '127.0.0.1', port: appPort ?? 0 })"))
    assert(source(matrix).includes("from '../playwright.config.js'"))
    const scratch = replaceOnce(source(worker), /^mkdirSync\(dataDir, \{ recursive: true \}\);/m,
      "if (!dataDir.startsWith(join(buildDir, '.artifacts', 'e2e', 'worker-'))) throw Error('Invalid scratch directory');\nmkdirSync(dataDir, { recursive: true });")
    edits.set(worker, replaceOnce(scratch, '    appPort = bound.port;',
      "    if (bound.port === 4180) throw Error('Expected an ephemeral test port');\n    appPort = bound.port;"))
    edits.set(fixture, matrixAdapter(source(fixture), dir))
    return edits
  }
  const launcher = job.launcher ?? job.script
  const script = source(launcher)
  assert(script.includes('--headless=new'), 'Expected headless Edge')
  assert.equal(script.split('--user-data-dir=').length, 2)
  assert(!script.includes(':4180'))
  if (job.launcher) {
    assert(script.includes("const profile=path.join(dir,'profile')") && script.includes("'--user-data-dir='+profile"))
    assert(source(job.script).includes('edge.cjs'))
  } else {
    assert(script.includes("'--user-data-dir='+dir+'/profile'"))
  }
  let adapted = replaceOnce(script, /^ *const dir=[^\r\n]*/m, 'const dir=' + JSON.stringify(dir) + ';')
  if (job.id === 'planner') {
    const run = 'const result=await run({evaluate,snap,send,delay,assert});'
    adapted = replaceOnce(adapted, run, run + '\n    await (' + provePair.toString() +
      ')(port,dir,' + JSON.stringify(jotarium + '/node_modules/playwright-core') + ');')
  }
  if (job.id === 'cockpit') {
    edits.set(job.script, replaceOnce(source(job.script), "'../research-platform/.venv/Scripts/python.exe'", JSON.stringify(python)))
  }
  edits.set(launcher, adapted)
  return edits
}

function freshEnvironment(work) {
  const temp = join(work, 'temp')
  mkdirSync(temp)
  const allow = /^(path|pathext|systemroot|windir|comspec|systemdrive|os|processor_architecture|number_of_processors|programfiles.*|programdata|userprofile|localappdata|appdata)$/i
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => allow.test(key)))
  return {...env, TEMP: temp, TMP: temp, TMPDIR: temp, PYTHONDONTWRITEBYTECODE: '1'}
}

function stage(job, work, commit) {
  const {files} = inspectJob(job, commit)
  const edits = adapters(job, work)
  const cwd = join(work, job.id === 'cockpit' ? 'cockpit' : 'app')
  mkdirSync(join(work, 'shots'))
  for (const file of files) {
    const target = join(cwd, file)
    mkdirSync(dirname(target), {recursive: true})
    if (edits.has(file)) writeFileSync(target, edits.get(file), {flag: 'wx'})
    else copyFileSync(checkedPath(job.repo, file), target)
  }
  for (const name of job.modules ?? []) {
    cpSync(join(job.repo, name), join(cwd, name), {
      recursive: true, force: false, errorOnExist: true,
      filter: file => !basename(file).startsWith('.') && !lstatSync(file).isSymbolicLink()
    })
  }
  if (job.id === 'cockpit') {
    const snapshot = join(work, 'research-platform', 'data', basename(prices))
    mkdirSync(dirname(snapshot), {recursive: true})
    copyFileSync(prices, snapshot)
    mkdirSync(dirname(join(cwd, ledger)), {recursive: true})
    copyFileSync(join(job.repo, ledger), join(cwd, ledger))
  }
  // Reject changes during staging, including a branch switch while waiting for memory.
  inspectJob(job, commit)
  return cwd
}

async function capture(job, work, commit) {
  const cwd = stage(job, work, commit)
  const env = freshEnvironment(work)
  function node(...args) {
    execFileSync(process.execPath, args, {cwd, env, windowsHide: true, stdio: 'inherit'})
  }
  if (job.id !== 'projects') return node(...productArgs(job))
  const {acquireE2eLock} = await import(pathToFileURL(join(cwd, 'scripts/e2e-lock.mjs')).href)
  acquireE2eLock({label: 'RAM day · Projects matrix'})
  // Build just the test application in this new tree. No shared dist, dev proxy,
  // default data directory, inherited session, or global setup cleanup.
  node('node_modules/typescript/bin/tsc', '-p', 'tsconfig.server.json')
  node('--input-type=module', '-e', [
    "import {build} from 'vite'",
    "import react from '@vitejs/plugin-react'",
    'await build({configFile:false,envFile:false,plugins:[react()],build:{emptyOutDir:false}})'
  ].join('\n'))
  writeFileSync(join(cwd, 'dist/build-id.json'), JSON.stringify({commit, buildId: commit.slice(0, 32)}), {flag: 'wx'})
  env.QUESTLOG_E2E_BUILD_DIR = cwd
  node(...productArgs(job))
}

const guarded = (job, id) => ['hx', 'check', '--', 'node', 'tools/ram-day-proof.mjs',
  '--capture', job.id, id, job.commit ?? 'unverified']
const productArgs = job => job.id === 'projects'
  ? ['node_modules/@playwright/test/cli.js', 'test', matrix, '--project=chromium',
    '--workers=1', '--retries=0', '--max-failures=1', '--reporter=list']
  : [job.script]

export function runGuard(command, token, launch = spawn) {
  assert(command.every(arg => /^[a-zA-Z0-9._/-]+$/.test(arg)), 'Invalid guard arguments')
  return new Promise((resolve, reject) => {
    const child = launch('cmd.exe', ['/d', '/s', '/c', command.join(' ')], {
      cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
      env: {...process.env, RAM_DAY_CAPTURE: token}
    })
    let log = ''
    for (const stream of [child.stdout, child.stderr]) {
      stream.setEncoding('utf8')
      stream.on('data', chunk => {
        process.stdout.write(chunk)
        log += chunk
      })
    }
    child.once('error', reject)
    child.once('close', (code, signal) => resolve({code, signal, log}))
  })
}

export function evidence(dir) {
  if (!existsSync(dir)) return []
  return readdirSync(dir).filter(name => /^[a-z0-9_-]+\.png$/i.test(name)
    && lstatSync(join(dir, name)).isFile() && lstatSync(join(dir, name)).size > 0).sort()
}

export async function runSerial(plan, run, publish) {
  const rows = plan.map(job => ({...job, status: 'not run', shots: [], error: ''}))
  await publish(rows)
  for (const row of rows) {
    row.status = 'running'
    await publish(rows)
    try {
      const result = await run(row)
      row.shots = result.shots ?? []
      row.log = result.log ?? ''
      if (result.code !== 0) throw Error('Exit ' + (result.signal ?? result.code))
      const missing = row.required.filter(name => !row.shots.includes(name + '.png'))
      if (missing.length) throw Error('Missing screenshots: ' + missing.join(', '))
      row.status = 'pass'
    } catch (error) {
      row.status = 'fail'
      row.error = [error.message, row.log].filter(Boolean).join('\n')
      await publish(rows)
      break
    }
    await publish(rows)
  }
  return rows
}

const html = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]))

export function report(rows, id) {
  const count = status => rows.filter(row => row.status === status).length
  const cards = rows.map(row => {
    const prefix = './' + id + '/' + row.id + '/shots/'
    const images = row.shots.map(file => {
      const url = html(prefix + encodeURIComponent(file))
      return '<a href="' + url + '"><img loading="lazy" src="' + url + '" alt="' +
        html(file) + '">' + html(file.slice(0, -4).replaceAll('-', ' ')) + '</a>'
    }).join('')
    return '<section><header><span>' + html(row.refs) + '</span><b data-state="' + row.status +
      '">' + row.status + '</b></header><h2>' + html(row.title) + '</h2><code>' +
      html(row.commit || 'Revision unavailable') + '</code><pre>' + html(row.command) +
      '\n' + html(row.productCommand) + '</pre>' +
      (row.error ? '<pre class="error">' + html(row.error) + '</pre>' : '') +
      (row.log && !row.error ? '<details><summary>Run log and receipt</summary><pre>' +
        html(row.log) + '</pre></details>' : '') +
      (images ? '<div>' + images + '</div>' : '') + '</section>'
  }).join('')
  return '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' file:; style-src \'unsafe-inline\'">' +
    '<title>RAM day · Capture results</title><style>' +
    'body{margin:auto;max-width:1120px;padding:4vw;background:#f2efe8;color:#182b34;font:16px/1.5 system-ui}' +
    'h1,h2{font:normal clamp(30px,5vw,58px)/1.1 Georgia;margin:.4em 0}h2{font-size:30px}' +
    'section{background:white;border:1px solid #ddd6c9;border-radius:16px;margin:22px 0;padding:24px}' +
    'header{display:flex;justify-content:space-between;font-size:14px;color:#405970}' +
    'b{background:#e8ebef;padding:2px 10px;border-radius:14px;text-transform:uppercase}' +
    '[data-state=pass]{background:#d7f0dd;color:#165239}[data-state=fail],.error{color:#8e2522;background:#ffe5de}' +
    'div{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(215px,100%),1fr));gap:16px;margin-top:18px}' +
    'img{width:100%;height:180px;object-fit:contain;background:#f5f5f4;border-radius:6px;display:block;margin-bottom:6px}' +
    'pre,code{overflow-wrap:anywhere;white-space:pre-wrap;font-size:13px}pre{padding:12px;background:#f3f5f6}' +
    'a,summary{color:#125d64;cursor:pointer}</style><main><h1>RAM day</h1><p>' + html(id) +
    ' · ' + count('pass') + ' passed · ' + count('fail') + ' failed · ' + count('not run') +
    ' not run</p>' + cards + '</main></html>'
}

export function planRows(plan, id) {
  return plan.map(job => ({
    id: job.id, title: job.title, refs: job.refs, commit: job.commit,
    command: guarded(job, id).join(' '), productCommand: 'node ' + productArgs(job).join(' '), required: job.shots
  }))
}

async function main(args) {
  if (args[0] === '--capture') {
    const [, name, id, commit] = args
    const job = jobs.find(entry => entry.id === name)
    assert(job && /^\d+-\d+$/.test(id) && /^[a-f0-9]{40}$/.test(commit))
    assert.equal(process.env.RAM_DAY_CAPTURE, id + '-' + name, 'Start with the guarded RAM day runner')
    if (job.pin) assert.equal(commit, job.pin)
    const run = checkedPath(root, join(output, id))
    const work = join(run, name)
    mkdirSync(work)
    return capture(job, work, commit)
  }
  assert(!args.length || (args.length === 1 && args[0] === '--dry-run'), 'Usage: node tools/ram-day-proof.mjs [--dry-run]')
  const dry = args.length === 1
  const id = Date.now() + '-' + process.pid
  const {plan, errors} = preflight()
  const rows = planRows(plan, id)
  for (const [index, job] of plan.entries()) {
    console.log(index + 1, job.title, job.refs, job.commit ?? 'unavailable')
    console.log('  ' + job.repo + '/' + job.script)
    console.log('  ' + rows[index].productCommand)
    console.log('  ' + rows[index].command)
    console.log('  Headless profile ' + join(output, id, job.id, 'shots/profile'))
  }
  console.log('Planner uses two tabs in the same Edge process. Projects uses a fresh loopback worker with synthetic data.')
  if (errors.length) {
    console.error(errors.join('\n'))
    process.exitCode = 1
  }
  if (dry) {
    console.log('Dry run ' + (errors.length ? 'failed' : 'passed') + '. No captures started.')
    return
  }
  mkdirSync(output, {recursive: true})
  checkedPath(root, output)
  const run = join(output, id)
  mkdirSync(run)
  const publish = results => {
    writeFileSync(join(run, 'results.json'), JSON.stringify(results, null, 2))
    writeFileSync(join(output, 'index.html'), report(results, id))
  }
  if (errors.length) {
    const first = plan.find(job => job.problem) ?? plan[0]
    publish(rows.map(row => ({
      ...row, shots: [], status: row.id === first.id ? 'fail' : 'not run',
      error: row.id === first.id ? errors.join('\n') : ''
    })))
    return
  }
  const results = await runSerial(rows, async row => {
    const result = await runGuard(row.command.split(' '), id + '-' + row.id)
    return {...result, shots: evidence(join(run, row.id, 'shots'))}
  }, publish)
  if (results.some(row => row.status !== 'pass')) process.exitCode = 1
  console.log(join(output, 'index.html'))
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  main(process.argv.slice(2)).catch(error => { console.error(error); process.exitCode = 1 })
}
