// Q-2605 Node test shim backend — runs inside a worker_threads Worker and
// emulates the browser `self` global so the *unmodified* browser worker file
// (glaze-web-worker.js) executes exactly as it would in a browser module
// worker, including transfer-list semantics.
import { parentPort, workerData } from 'node:worker_threads'

const selfObj = {
  onmessage: null,
  postMessage: (msg, transfer) => parentPort.postMessage(msg, transfer || undefined),
}
globalThis.self = selfObj

await import(workerData.workerPath)   // registers self.onmessage
parentPort.on('message', (data) => {
  if (selfObj.onmessage) selfObj.onmessage({ data })
})
