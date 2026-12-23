// before/after benchmark on identical inputs.
// BEFORE: exact Q-2599 committed sampler+adapter (bench-orig/)
// AFTER: optimized sampler + sequential adapter, and pooled parallel renderer
import { renderPatternRGBA as origPlanar, renderPatternCylRGBA as origCyl } from './bench-orig/glaze-raster.mjs'
import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'
import { GlazePool } from './glaze-raster-parallel.mjs'
import { PATTERN_IDS } from './patterns.mjs'

function bench(fn, label) {
  const rows = {}
  for (const size of [256, 512, 1024]) {
    let total = 0, worst = 0, worstId = 0
    for (const id of PATTERN_IDS) {
      const t0 = performance.now()
      fn(id, size, size, { seed: 0 })
      const dt = performance.now() - t0
      total += dt
      if (dt > worst) { worst = dt; worstId = id }
    }
    rows[size] = { total: Math.round(total), worst: Math.round(worst), worstId }
  }
  console.log(label, JSON.stringify(rows))
  return rows
}

// warmup for fair JIT comparison
for (const id of PATTERN_IDS) { origPlanar(id, 64, 64, {}); renderPatternRGBA(id, 64, 64, {}) }
const before = bench(origPlanar, 'BEFORE planar (Q-2599 original):')
const afterSeq = bench(renderPatternRGBA, 'AFTER planar sequential:')

const pool = new GlazePool()
await pool.renderPatternRGBA(2, 256, 256, {})  // pool warmup
const afterPar = {}
for (const size of [256, 512, 1024]) {
  const t0 = performance.now()
  await Promise.all(PATTERN_IDS.map((id) => pool.renderPatternRGBA(id, size, size, { seed: 0 })))
  afterPar[size] = { batchTotal: Math.round(performance.now() - t0) }
  // single-render latency, warm
  const t1 = performance.now()
  await pool.renderPatternRGBA(6, size, size, { seed: 0 })
  afterPar[size].singleId6 = Math.round(performance.now() - t1)
}
console.log('AFTER planar parallel-pool:', JSON.stringify(afterPar))
// cyl spot
const t2 = performance.now()
await Promise.all(PATTERN_IDS.map((id) => pool.renderPatternCylRGBA(id, 512, 512, { seed: 0 })))
console.log('AFTER cyl parallel batch 12x512:', Math.round(performance.now() - t2), 'ms')
const t3 = performance.now()
for (const id of PATTERN_IDS) origCyl(id, 512, 512, {})
console.log('BEFORE cyl batch 12x512:', Math.round(performance.now() - t3), 'ms')
pool.close()
