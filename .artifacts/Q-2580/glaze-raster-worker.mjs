// Q-2602 pooled worker — receives row-band jobs, computes pixels with the
// exact same samplers and pixel-centre coordinate expressions as the
// sequential adapter. Persistent: JIT-warm across renders.
import { parentPort } from 'node:worker_threads'
import { samplePattern, samplePatternCyl } from './patterns.mjs'

parentPort.on('message', (job) => {
  const { id, width, height, options, mode, rowStart, rowEnd, sab, seq } = job
  const out = new Uint8Array(sab)
  const sample = mode === 'cyl' ? samplePatternCyl : samplePattern
  for (let j = rowStart; j < rowEnd; j++) {
    const zc = mode === 'cyl' ? 1 - (j + 0.5) / height : ((j + 0.5) / height) * 2.04 - 1.02
    let o = j * width * 4
    for (let i = 0; i < width; i++, o += 4) {
      const xc = mode === 'cyl' ? (i + 0.5) / width : ((i + 0.5) / width) * 2.04 - 1.02
      const rgb = sample(id, xc, zc, options)
      out[o] = rgb[0]; out[o + 1] = rgb[1]; out[o + 2] = rgb[2]; out[o + 3] = 255
    }
  }
  parentPort.postMessage({ seq })
})
