// Q-2605 browser Web Worker entry — plain ES module, no Node APIs, no
// SharedArrayBuffer (works without cross-origin isolation). Receives row-band
// jobs, renders with the shared core (exact same sampler and pixel-centre
// math as the sequential adapter) and transfers the band buffer back.
//
// Protocol:
//   in:  { seq, id, width, height, options, mode, rowStart, rowEnd }
//   out: { seq, buffer }  — ArrayBuffer of (rowEnd-rowStart)*width*4 bytes,
//                           transferred (zero-copy), rows in order
//   err: { seq, error }   — message string if rendering threw

import { renderBandInto } from './glaze-raster-core.mjs'

self.onmessage = (e) => {
  const { seq, id, width, height, options, mode, rowStart, rowEnd } = e.data
  try {
    const rows = rowEnd - rowStart
    const buffer = new ArrayBuffer(rows * width * 4)
    renderBandInto(id, width, height, options, mode, rowStart, rowEnd, new Uint8Array(buffer), 0)
    self.postMessage({ seq, buffer }, [buffer])
  } catch (err) {
    self.postMessage({ seq, error: String(err && err.message || err) })
  }
}
