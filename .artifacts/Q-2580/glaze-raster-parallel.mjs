// Q-2602 parallel fast path — persistent worker_threads row-band renderer.
//
// STRICT BYTE PARITY: every pixel is computed by the exact same imported
// samplePattern/samplePatternCyl functions with the exact same pixel-centre
// coordinate expressions as renderPatternRGBA/renderPatternCylRGBA. Workers
// only split rows; no math is changed, reordered, approximated or cached
// across pixels. Output buffers are bit-identical to the sequential adapter
// for every id/mode/seed/palette (verified in test-raster.mjs).
//
// A long-lived pool amortizes worker startup and JIT warmup across renders —
// the intended use is warming a cache of several textures in one batch:
//
//   import { GlazePool } from './glaze-raster-parallel.mjs'
//   const pool = new GlazePool()                 // default: min(cores, 8) workers
//   const buf = await pool.renderPatternRGBA(2, 512, 512, { seed: 0 })
//   // ... more renders, same pool ...
//   pool.close()                                 // or leave open for app lifetime
//
// buf is a Uint8Array view over a SharedArrayBuffer of width*height*4 bytes;
// copy into Uint8ClampedArray for ImageData exactly as with the sequential
// adapter. Concurrent renders on one pool are supported (jobs interleave by
// row band, pixels never overlap).

import { Worker } from 'node:worker_threads'
import os from 'node:os'

export class GlazePool {
  constructor(threads) {
    this.size = Math.max(1, Math.min(threads || os.cpus().length, 8))
    this.workers = []
    this.waiting = []   // idle workers
    this.queue = []     // pending jobs
    this.pending = new Map()
    this.seq = 0
    for (let t = 0; t < this.size; t++) {
      const w = new Worker(new URL('./glaze-raster-worker.mjs', import.meta.url))
      w.on('message', ({ seq }) => {
        const resolve = this.pending.get(seq)
        this.pending.delete(seq)
        this.waiting.push(w)
        this._pump()
        resolve()
      })
      w.on('error', (err) => { throw err })
      this.workers.push(w)
      this.waiting.push(w)
    }
  }
  _pump() {
    while (this.waiting.length && this.queue.length) {
      const w = this.waiting.pop()
      const job = this.queue.shift()
      w.postMessage(job, [])
    }
  }
  _dispatch(mode, id, width, height, options) {
    const bands = Math.min(this.size, height)
    const rowsPer = Math.ceil(height / bands)
    const sab = new SharedArrayBuffer(width * height * 4)
    const parts = []
    for (let b = 0; b < bands; b++) {
      const rowStart = b * rowsPer
      const rowEnd = Math.min(height, rowStart + rowsPer)
      if (rowStart >= rowEnd) break
      const seq = ++this.seq
      parts.push(new Promise((resolve) => this.pending.set(seq, resolve)))
      this.queue.push({ id, width, height, options: { ...options }, mode, rowStart, rowEnd, sab, seq })
    }
    this._pump()
    return Promise.all(parts).then(() => new Uint8Array(sab))
  }
  renderPatternRGBA(id, width, height, options = {}) {
    if (!Number.isInteger(width) || width < 1 || !Number.isInteger(height) || height < 1) {
      throw new Error('width and height must be positive integers')
    }
    return this._dispatch('planar', id, width, height, options)
  }
  renderPatternCylRGBA(id, width, height, options = {}) {
    if (!Number.isInteger(width) || width < 1 || !Number.isInteger(height) || height < 1) {
      throw new Error('width and height must be positive integers')
    }
    return this._dispatch('cyl', id, width, height, options)
  }
  close() { for (const w of this.workers) w.terminate() }
}

// Convenience one-shot wrappers (own short-lived pool; prefer a shared
// GlazePool when rendering more than one texture).
export async function renderPatternRGBAParallel(id, width, height, options = {}) {
  const pool = new GlazePool(options.threads)
  try { return await pool.renderPatternRGBA(id, width, height, options) } finally { pool.close() }
}
export async function renderPatternCylRGBAParallel(id, width, height, options = {}) {
  const pool = new GlazePool(options.threads)
  try { return await pool.renderPatternCylRGBA(id, width, height, options) } finally { pool.close() }
}
