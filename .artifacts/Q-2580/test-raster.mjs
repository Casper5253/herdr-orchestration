// Q-2599 focused tests for the RGBA raster adapter. Pure Node, no dependencies.
import { samplePattern, samplePatternCyl, PATTERN_IDS } from './patterns.mjs'
import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'

let failures = 0
function check(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }

// 1: exact pixel agreement with direct samples at documented pixel centres,
//    both modes, every id, multiple seeds, palettes where applicable
for (const id of PATTERN_IDS) {
  const W = 37, H = 29  // odd sizes catch centre-math errors
  for (const seed of [0, 3]) {
    const opts = { seed }
    const buf = renderPatternRGBA(id, W, H, opts)
    check(buf.length === W * H * 4, `id ${id} planar length`)
    let alphaBad = 0
    for (let k = 3; k < buf.length; k += 4) if (buf[k] !== 255) alphaBad++
    check(alphaBad === 0, `id ${id} planar ${alphaBad} non-opaque pixels`)
    // verify a spread of exact pixels against direct samples
    for (const [i, j] of [[0, 0], [W - 1, H - 1], [5, 17], [W >> 1, H >> 1], [W - 3, 2]]) {
      const x = ((i + 0.5) / W) * 2.04 - 1.02
      const z = ((j + 0.5) / H) * 2.04 - 1.02
      const c = samplePattern(id, x, z, opts)
      const o = (j * W + i) * 4
      check(buf[o] === c[0] && buf[o + 1] === c[1] && buf[o + 2] === c[2] && buf[o + 3] === 255,
        `id ${id} planar pixel (${i},${j}) mismatch seed ${seed}`)
    }
    const cbuf = renderPatternCylRGBA(id, W, H, opts)
    for (const [i, j] of [[0, 0], [W - 1, H - 1], [11, 7], [W >> 1, H >> 1]]) {
      const az = (i + 0.5) / W
      const hgt = 1 - (j + 0.5) / H
      const c = samplePatternCyl(id, az, hgt, opts)
      const o = (j * W + i) * 4
      check(cbuf[o] === c[0] && cbuf[o + 1] === c[1] && cbuf[o + 2] === c[2] && cbuf[o + 3] === 255,
        `id ${id} cyl pixel (${i},${j}) mismatch seed ${seed}`)
    }
  }
}

// 2: palette variants render distinctly and match direct samples
for (const [id, pal] of [[17, 'a'], [17, 'b'], [26, 'a'], [26, 'b']]) {
  const buf = renderPatternRGBA(id, 32, 32, { palette: pal })
  const c = samplePattern(id, ((0.5) / 32) * 2.04 - 1.02, ((0.5) / 32) * 2.04 - 1.02, { palette: pal })
  check(buf[0] === c[0] && buf[1] === c[1] && buf[2] === c[2], `palette ${id}${pal} mismatch`)
  const def = renderPatternRGBA(id, 32, 32)
  let diff = 0
  for (let k = 0; k < buf.length; k += 4) if (buf[k] !== def[k]) diff++
  check(diff > 30, `palette ${id}${pal} not visually distinct from default (${diff} px)`)  // fish cover only ~7.6% of pixels; stars ~40%
}

// 3: input validation
for (const bad of [[0, 10], [10, 0], [-5, 10], [10.5, 10]]) {
  let threw = false
  try { renderPatternRGBA(2, bad[0], bad[1]) } catch { threw = true }
  check(threw, `no throw for bad dims ${bad}`)
}

// 4: unchanged source defaults — adapter never mutates sampler behavior:
// repeated interleaved renders are bit-identical
{
  const a = renderPatternRGBA(17, 24, 24)
  renderPatternRGBA(17, 24, 24, { palette: 'b' })
  renderPatternCylRGBA(2, 24, 24, { seed: 9 })
  const b = renderPatternRGBA(17, 24, 24)
  check(a.every((v, k) => v === b[k]), 'adapter interleaving altered default output')
}

// 5: wall time + memory for 256/512/1024
console.log('\nperf (planar full grid, id 17 = heaviest lattice, id 2 lightest):')
for (const id of [17, 2]) {
  for (const size of [256, 512, 1024]) {
    const t0 = process.hrtime.bigint()
    renderPatternRGBA(id, size, size)
    const t1 = process.hrtime.bigint()
    const ms = Number(t1 - t0) / 1e6
    const memMB = (size * size * 4) / 1048576
    console.log(`  id ${id} ${size}px: ${ms.toFixed(0)} ms, buffer ${memMB.toFixed(1)} MiB (${(ms * 1000 / (size * size)).toFixed(2)} us/px)`)
  }
}
for (const size of [256, 512, 1024]) {
  const t0 = process.hrtime.bigint()
  renderPatternCylRGBA(2, size, size)
  const t1 = process.hrtime.bigint()
  console.log(`  cyl id 2 ${size}px: ${(Number(t1 - t0) / 1e6).toFixed(0)} ms`)
}

if (failures) { console.error(`\n${failures} FAILURES`); process.exit(1) }
console.log('\nall raster adapter assertions passed')
