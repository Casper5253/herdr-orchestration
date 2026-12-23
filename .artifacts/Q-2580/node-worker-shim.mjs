// Q-2605 Worker-compatible shim for offline Node tests — implements the
// browser Worker API surface used by GlazeWebPool (constructor(url, {type}),
// postMessage, onmessage, onerror, terminate) on top of node:worker_threads,
// executing the real browser worker file unmodified. Test-only; not shipped
// to the browser.
import { Worker as NodeWorker } from 'node:worker_threads'
import { fileURLToPath } from 'node:url'

const BACKEND = fileURLToPath(new URL('./node-shim-backend.mjs', import.meta.url))

export class WorkerShim {
  constructor(url, _opts = {}) {
    const workerPath = url instanceof URL ? fileURLToPath(url) : String(url)
    this.onmessage = null
    this.onerror = null
    this.inner = new NodeWorker(BACKEND, { workerData: { workerPath } })
    this.inner.on('message', (msg) => { if (this.onmessage) this.onmessage({ data: msg }) })
    this.inner.on('error', (err) => { if (this.onerror) this.onerror(err) })
  }
  postMessage(obj) { this.inner.postMessage(obj) }
  terminate() { return this.inner.terminate() }
}
