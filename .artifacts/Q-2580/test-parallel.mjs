// Q-2602 focused tests: strict byte parity of the pooled parallel renderer
// against the sequential adapter (which itself is pixel-verified against
// direct samples in test-raster.mjs), full images, all ids/modes/seeds/palettes.
import { PATTERN_IDS } from './patterns.mjs'
import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'
import { GlazePool } from './glaze-raster-parallel.mjs'

let failures = 0
function check(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }

const pool = new GlazePool()
const W = 67, H = 41  // odd dims; also forces uneven row bands
for (const id of PATTERN_IDS) {
  for (const seed of [0, 3]) {
    for (const palette of [undefined, 'a', 'b']) {
      const opts = { seed }
      if (palette) opts.palette = palette
      for (const mode of ['planar', 'cyl']) {
        const seq = mode === 'planar' ? renderPatternRGBA(id, W, H, opts) : renderPatternCylRGBA(id, W, H, opts)
        const par = mode === 'planar' ? await pool.renderPatternRGBA(id, W, H, opts) : await pool.renderPatternCylRGBA(id, W, H, opts)
        check(seq.length === par.length, `len ${id} ${mode} seed ${seed} pal ${palette}`)
        let diff = 0
        for (let k = 0; k < seq.length; k++) if (seq[k] !== par[k]) diff++
        check(diff === 0, `id ${id} ${mode} seed ${seed} pal ${palette}: ${diff} bytes differ`)
      }
    }
  }
}
console.log('full-image parity: all ids x both modes x seeds {0,3} x palettes {default,a,b} checked')

// larger-image parity spot check at 256px, both modes, concurrent dispatch
await Promise.all(PATTERN_IDS.map(async (id) => {
  for (const mode of ['planar', 'cyl']) {
    const seq = mode === 'planar' ? renderPatternRGBA(id, 256, 256, {}) : renderPatternCylRGBA(id, 256, 256, {})
    const par = mode === 'planar' ? await pool.renderPatternRGBA(id, 256, 256, {}) : await pool.renderPatternCylRGBA(id, 256, 256, {})
    let diff = 0
    for (let k = 0; k < seq.length; k++) if (seq[k] !== par[k]) diff++
    check(diff === 0, `256px id ${id} ${mode}: ${diff} bytes differ`)
  }
}))
console.log('256px concurrent parity checked')

// concurrent interleaved renders don't corrupt each other
const [ra, rb] = await Promise.all([
  pool.renderPatternRGBA(6, 128, 128, { seed: 1 }),
  pool.renderPatternCylRGBA(17, 128, 128, { seed: 2, palette: 'b' }),
])
const sa = renderPatternRGBA(6, 128, 128, { seed: 1 })
const sb = renderPatternCylRGBA(17, 128, 128, { seed: 2, palette: 'b' })
let d2 = 0
for (let k = 0; k < ra.length; k++) { if (ra[k] !== sa[k]) d2++; if (rb[k] !== sb[k]) d2++ }
check(d2 === 0, 'interleaved concurrent renders differ')
// input validation
let threw = 0
try { await pool.renderPatternRGBA(2, 0, 10) } catch { threw++ }
try { await pool.renderPatternCylRGBA(2, 10, -1) } catch { threw++ }
check(threw === 2, 'validation should throw for non-positive dims')
pool.close()

if (failures) { console.error(failures, 'failures'); process.exit(1) }
console.log('all parallel fast-path assertions passed')
