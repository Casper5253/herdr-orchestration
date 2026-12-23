// Q-2605 focused offline tests: browser worker-pool adapter run against the
// Worker-compatible Node shim, byte parity against the exact sequential adapter.
import { PATTERN_IDS } from './patterns.mjs'
import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'
import { GlazeWebPool, glazeCacheKey } from './glaze-web-pool.mjs'
import { WorkerShim } from './node-worker-shim.mjs'

let failures = 0
function check(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }
function diffBytes(a, b) {
  if (a.length !== b.length) return -1
  let d = 0
  for (let k = 0; k < a.length; k++) if (a[k] !== b[k]) d++
  return d
}
function eqErr(e, substr) { return e && String(e.message || e).includes(substr) }

// --- 1. byte parity: all ids x both modes x seeds x palettes, awkward sizes ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 4 })
  check(pool.parallel === true, 'pool should be in parallel mode with shim')
  const sizes = [[67, 41], [1, 1], [3, 7], [16, 1]]  // uneven bands, degenerate dims
  for (const [W, H] of sizes) {
    for (const id of PATTERN_IDS) {
      for (const seed of [0, 3]) {
        for (const palette of [undefined, 'a', 'b']) {
          const opts = { seed }
          if (palette) opts.palette = palette
          for (const mode of ['planar', 'cyl']) {
            const exact = mode === 'planar' ? renderPatternRGBA(id, W, H, opts) : renderPatternCylRGBA(id, W, H, opts)
            const got = mode === 'planar' ? await pool.renderPatternRGBA(id, W, H, opts) : await pool.renderPatternCylRGBA(id, W, H, opts)
            const d = diffBytes(exact, got)
            check(d === 0, `parity ${id} ${mode} ${W}x${H} seed ${seed} pal ${palette}: ${d} bytes differ`)
          }
        }
      }
    }
  }
  console.log('parity: 12 ids x 2 modes x 2 seeds x 3 palettes x 4 awkward sizes all bit-identical')
  pool.close()
}

// --- 2. concurrent requests interleaved, incl. more renders than workers ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 2 })
  const jobs = []
  const expect = []
  for (let r = 0; r < 10; r++) {
    const id = PATTERN_IDS[r % PATTERN_IDS.length]
    const opts = { seed: r }
    jobs.push(pool.renderPatternRGBA(id, 32, 24, opts))
    expect.push(renderPatternRGBA(id, 32, 24, opts))
  }
  const got = await Promise.all(jobs)
  for (let r = 0; r < 10; r++) check(diffBytes(got[r], expect[r]) === 0, `concurrent render ${r} mismatch`)
  console.log('concurrency: 10 interleaved renders on 2 workers all bit-identical')
  pool.close()
}

// --- 3. cache key + getOrRender ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 2 })
  const a = await pool.getOrRender(17, 'planar', 32, 32, { seed: 1, palette: 'b' })
  const b = await pool.getOrRender(17, 'planar', 32, 32, { seed: 1, palette: 'b' })
  check(a === b, 'cache hit should return identical buffer object')
  const c = await pool.getOrRender(17, 'planar', 32, 32, { seed: 2, palette: 'b' })
  check(c !== b, 'different seed must not hit cache')
  check(diffBytes(a, renderPatternRGBA(17, 32, 32, { seed: 1, palette: 'b' })) === 0, 'cached buffer parity')
  check(glazeCacheKey(2, 'planar', 256, 256, 0, '') === '2|planar|256x256|s0|p-', 'canonical key shape')
  check(glazeCacheKey('02', 'cyl', 256, 256, 3, 'a') === '2|cyl|256x256|s3|pa', 'key normalizes string id')
  check(glazeCacheKey(2, 'planar', 256, 256, 0, '') !== glazeCacheKey(2, 'cyl', 256, 256, 0, ''), 'mode in key')
  console.log('cache: keys canonical, hits/misses correct')
  pool.close()
}

// --- 4. sequential fallback: no Worker available at all ---
{
  const pool = new GlazeWebPool({ WorkerImpl: null })
  check(pool.parallel === false, 'should fall back when no Worker impl')
  for (const id of PATTERN_IDS) {
    const got = await pool.renderPatternRGBA(id, 33, 21, { seed: 1 })
    check(diffBytes(got, renderPatternRGBA(id, 33, 21, { seed: 1 })) === 0, `fallback parity id ${id}`)
  }
  console.log('fallback: sequential in-page path bit-identical, all ids')
  pool.close()
}

// --- 5. close semantics: pending rejected, idempotent, renders after close throw ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 1 })
  const slow = pool.renderPatternRGBA(6, 256, 256, {})   // in flight
  const queued = pool.renderPatternRGBA(8, 256, 256, {}) // queued behind it
  pool.close()
  let rejected = 0
  try { await slow } catch (e) { if (eqErr(e, 'closed')) rejected++ }
  try { await queued } catch (e) { if (eqErr(e, 'closed')) rejected++ }
  check(rejected >= 1, `close should reject pending jobs (got ${rejected})`)
  pool.close()  // idempotent — must not throw
  let threw = 0
  try { await pool.renderPatternRGBA(2, 8, 8, {}) } catch (e) { if (eqErr(e, 'closed')) threw++ }
  check(threw === 1, 'render after close must reject')
  console.log('close: pending rejected, idempotent, post-close renders reject')
}

// --- 6. failure handling: worker errors retire the pool and reject in-flight jobs ---
{
  class BadWorker {
    constructor() { this.onmessage = null; this.onerror = null }
    postMessage() { setTimeout(() => { if (this.onerror) this.onerror(new Error('boom')) }, 0) }
    terminate() {}
  }
  const pool = new GlazeWebPool({ WorkerImpl: BadWorker, threads: 1 })
  let err = null
  try { await pool.renderPatternRGBA(2, 16, 16, {}) } catch (e) { err = e }
  check(err !== null && eqErr(err, 'worker error'), 'in-flight job must reject on worker error')
  check(pool.parallel === false, 'pool retires to fallback after worker error')
  // after failure, renders still succeed via sequential fallback with exact bytes
  const got = await pool.renderPatternRGBA(2, 16, 16, {})
  check(diffBytes(got, renderPatternRGBA(2, 16, 16, {})) === 0, 'post-failure fallback render parity')
  console.log('failure: worker error rejects in-flight, retires pool, fallback still exact')
  pool.close()
}

// --- 7. worker-level render error propagation (bad id inside worker) ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 2 })
  let err = null
  try { await pool.renderPatternRGBA(999, 16, 16, {}) } catch (e) { err = e }
  check(err !== null && eqErr(err, 'render failed'), 'unknown id error propagates from worker, got: ' + err)
  const ok = await pool.renderPatternRGBA(2, 16, 16, {})
  check(diffBytes(ok, renderPatternRGBA(2, 16, 16, {})) === 0, 'pool still healthy after a per-job error')
  console.log('job errors propagate without killing the pool')
  pool.close()
}

// --- 8. input validation + queue bound ---
{
  const pool = new GlazeWebPool({ WorkerImpl: WorkerShim, threads: 1, maxQueue: 2 })
  let threw = 0
  try { await pool.renderPatternRGBA(2, 0, 8, {}) } catch { threw++ }
  try { await pool.renderPatternCylRGBA(2, 8, -3, {}) } catch { threw++ }
  try { await pool.renderPatternRGBA(2, 8.5, 8, {}) } catch { threw++ }
  check(threw === 3, 'invalid dims must reject')
  console.log('validation: bad dims reject')
  // queue bound: with 1 worker, flood large renders — beyond maxQueue queued
  // bands, new renders reject immediately with backpressure
  const flood = []
  for (let r = 0; r < 8; r++) flood.push(pool.renderPatternRGBA(6, 256, 256, { seed: r }).then(
    () => 'ok', (e) => String(e.message || e)))
  const results = await Promise.all(flood)
  check(results.some((r) => r.includes('queue full')), 'backpressure: over-queue renders reject with queue full')
  check(results.some((r) => r === 'ok' || r.includes('closed') || r.includes('full')), 'flood settled')
  console.log('backpressure: maxQueue bound enforced')
  pool.close()
}

if (failures) { console.error(failures, 'failures'); process.exit(1) }
console.log('all web-pool adapter assertions passed')
