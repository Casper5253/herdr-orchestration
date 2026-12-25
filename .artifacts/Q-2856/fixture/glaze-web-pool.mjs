// Q-2605 browser-compatible off-main-thread glaze raster adapter.
//
// Bounded Web Worker pool with transferable row-band buffers (no
// SharedArrayBuffer — no cross-origin isolation needed), explicit close and
// error handling, and an in-page sequential fallback when workers are
// unavailable. Environment-agnostic ES module: in the browser it uses the
// native Worker; in tests a Worker-compatible shim is injected.
//
// Usage (browser, static or bundled serving):
//   import { GlazeWebPool } from './glaze-web-pool.mjs'
//   const pool = new GlazeWebPool()          // workers sized to hardwareConcurrency
//   const buf = await pool.renderPatternRGBA(2, 512, 512, { seed: 0 })
//   // buf is a Uint8Array(width*height*4) — same bytes as the sequential adapter
//   const warm = await pool.getOrRender(2, 'planar', 512, 512, { seed: 0 })  // cached
//   pool.close()                             // rejects pending, terminates workers
//
// Byte parity: band rendering runs the shared core module with the exact same
// sampler functions and pixel-centre coordinate expressions as the sequential
// Node adapter, so output bytes are identical (verified in test-web-pool.mjs).

import { renderBandInto, validateDims, glazeCacheKey } from './glaze-raster-core.mjs'

const DEFAULT_WORKER_URL = () => new URL('./glaze-web-worker.js', import.meta.url)

export class GlazeWebPool {
  // options.threads: worker count override (default min(hardwareConcurrency, 8),
  //   at least 1). options.maxQueue: bound on queued render requests — beyond it
  //   renders reject immediately (backpressure), default 64.
  // options.WorkerImpl / options.workerUrl: injection point for tests or custom
  //   bundling; defaults to the platform Worker and the bundled module URL.
  constructor(options = {}) {
    this.maxQueue = options.maxQueue || 64
    this.maxCache = options.maxCache === undefined ? Infinity : Math.max(0, options.maxCache | 0)
    this.workerUrl = options.workerUrl || DEFAULT_WORKER_URL()
    const hc = (typeof navigator !== 'undefined' && navigator.hardwareConcurrency) || 4
    this.size = Math.max(1, Math.min(options.threads || hc, 8))
    this.WorkerImpl = options.WorkerImpl || (typeof Worker !== 'undefined' ? Worker : null)
    this.workers = []
    this.idle = []
    this.bands = []      // queued single-band jobs
    this.pending = new Map()
    this.seq = 0
    this.closed = false
    this.cache = new Map()
    this.failed = false
    if (this.WorkerImpl) {
      try {
        for (let t = 0; t < this.size; t++) this._spawn()
      } catch (err) {
        for (const w of this.workers) { try { w.terminate() } catch { /* ignore */ } }
        this.failed = true   // construction failed — sequential fallback
        this.workers = []
        this.idle = []
      }
    } else {
      this.failed = true
    }
  }

  get parallel() { return !this.failed }

  _spawn() {
    const w = new this.WorkerImpl(this.workerUrl, { type: 'module' })
    w.onmessage = (e) => {
      const { seq, buffer, error } = e.data
      const job = this.pending.get(seq)
      this.pending.delete(seq)
      if (!this.closed) {
        this.idle.push(w)
        this._pump()
      }
      if (!job) return
      if (error) job.reject(new Error('worker render failed: ' + error))
      else job.resolve(buffer)
    }
    w.onerror = (err) => {
      // worker-level failure: reject all in-flight and queued band jobs and
      // retire every worker. The pool itself stays open — subsequent renders
      // use the in-page sequential fallback with identical output bytes.
      this.failed = true
      const reason = new Error('worker error: ' + (err && err.message || 'unknown'))
      for (const [, job] of this.pending) job.reject(reason)
      this.pending.clear()
      for (const band of this.bands) band.reject(reason)
      this.bands.length = 0
      for (const ww of this.workers) { try { ww.terminate() } catch { /* ignore */ } }
      this.workers = []
      this.idle = []
    }
    this.workers.push(w)
    this.idle.push(w)
  }

  _pump() {
    while (!this.closed && this.idle.length && this.bands.length) {
      const w = this.idle.pop()
      const band = this.bands.shift()
      this.pending.set(band.seq, band)
      w.postMessage(band.msg)   // plain object; buffer comes back transferred
    }
  }

  // Internal: render one image across the pool, assembling transferred bands.
  async _render(mode, id, width, height, options) {
    validateDims(width, height)
    if (this.closed) throw new Error('pool is closed')
    if (this.failed) return this._renderSequential(mode, id, width, height, options)
    if (this.bands.length >= this.maxQueue) throw new Error('render queue full (maxQueue ' + this.maxQueue + ')')

    const bandsN = Math.min(this.size, height)
    const rowsPer = Math.ceil(height / bandsN)
    const out = new Uint8Array(width * height * 4)
    const parts = []
    for (let b = 0; b < bandsN; b++) {
      const rowStart = b * rowsPer
      const rowEnd = Math.min(height, rowStart + rowsPer)
      if (rowStart >= rowEnd) break
      const seq = ++this.seq
      parts.push(new Promise((resolve, reject) => {
        this.bands.push({
          seq, resolve, reject, rowStart,
          msg: { seq, id, width, height, options: { ...options }, mode, rowStart, rowEnd },
        })
      }).then((buffer) => {
        out.set(new Uint8Array(buffer), rowStart * width * 4)   // one row-copy per band
      }))
    }
    this._pump()
    await Promise.all(parts)
    return out
  }

  // In-page sequential fallback — same shared core, same bytes, no workers.
  _renderSequential(mode, id, width, height, options) {
    const out = new Uint8Array(width * height * 4)
    renderBandInto(id, width, height, { ...options }, mode, 0, height, out, 0)
    return out
  }

  renderPatternRGBA(id, width, height, options = {}) {
    return Promise.resolve(this._render('planar', id, width, height, options))
  }
  renderPatternCylRGBA(id, width, height, options = {}) {
    return Promise.resolve(this._render('cyl', id, width, height, options))
  }
  renderPatternCornerRGBA(id, width, height, options = {}) {
    return Promise.resolve(this._render('corner', id, width, height, options))
  }

  // Cache-keyed get-or-render. Key: (id, mode, width, height, seed, palette).
  // Cached buffers are immutable by convention — do not mutate them in place;
  // copy if you need a private version.
  async getOrRender(id, mode, width, height, options = {}) {
    const key = glazeCacheKey(id, mode, width, height, options.seed || 0, options.palette || '')
    const hit = this.cache.get(key)
    if (hit) {
      this.cache.delete(key)
      this.cache.set(key, hit)
      return hit
    }
    const buf = await this._render(mode, id, width, height, options)
    if (this.maxCache > 0) {
      this.cache.set(key, buf)
      if (this.cache.size > this.maxCache) this.cache.delete(this.cache.keys().next().value)
    }
    return buf
  }
  cacheKey(id, mode, width, height, seed = 0, palette = '') {
    return glazeCacheKey(id, mode, width, height, seed, palette)
  }

  // Explicit close: rejects queued/rendered-but-unfinished jobs, terminates
  // workers, keeps resolved cache entries usable. Idempotent.
  close() {
    if (this.closed) return
    this.closed = true
    for (const band of this.bands) band.reject(new Error('pool closed'))
    this.bands.length = 0
    for (const [, job] of this.pending) job.reject(new Error('pool closed'))
    this.pending.clear()
    for (const w of this.workers) { try { w.terminate() } catch { /* ignore */ } }
    this.workers = []
    this.idle = []
  }
}

export { glazeCacheKey }
