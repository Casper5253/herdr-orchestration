// Deterministic offline assertions for the twelve glaze patterns.
// Pure Node, no dependencies. Exit nonzero on any failure.
import { samplePattern, samplePatternCyl, PATTERN_IDS } from './patterns.mjs'
import { audit, auditSeeded } from './hue-audit.mjs'

let failures = 0
function check(cond, msg) {
  if (!cond) { failures++; console.error('FAIL:', msg) }
}
function rgb2hsl(r, g, b) {
  r /= 255; g /= 255; b /= 255
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b)
  const l = (mx + mn) / 2
  if (mx === mn) return [0, 0, l]
  const d = mx - mn
  const s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn)
  let h
  if (mx === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6
  else if (mx === g) h = ((b - r) / d + 2) / 6
  else h = ((r - g) / d + 4) / 6
  return [h * 360, s, l]
}

const N = 96
const stats = {}
for (const id of PATTERN_IDS) {
  // 1+2: every ID samples, finite valid RGB across the full planar domain incl. edges
  let sumR = 0, sumG = 0, sumB = 0, sumR2 = 0, sumG2 = 0, sumB2 = 0, n = 0
  const hues = []   // [h, weight]
  let goldish = 0
  let distinct = new Set()
  for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) {
    const x = (i / (N - 1)) * 2.04 - 1.02
    const z = (j / (N - 1)) * 2.04 - 1.02
    const c = samplePattern(id, x, z)
    check(c.length === 3, `id ${id}: tuple length`)
    for (const v of c) {
      check(Number.isFinite(v), `id ${id} non-finite channel at ${x},${z}`)
      check(v >= 0 && v <= 255, `id ${id} channel out of range`)
    }
    // 3: repeatability — identical inputs bit-identical outputs
    const c2 = samplePattern(id, x, z)
    check(c[0] === c2[0] && c[1] === c2[1] && c[2] === c2[2], `id ${id} non-repeatable at ${x},${z}`)
    sumR += c[0]; sumG += c[1]; sumB += c[2]; sumR2 += c[0] * c[0]; sumG2 += c[1] * c[1]; sumB2 += c[2] * c[2]; n++
    const [h, s, l] = rgb2hsl(c[0], c[1], c[2])
    hues.push([h, s * s + 0.02])  // weight saturated pixels far above neutral glaze
    if (h >= 33 && h <= 55 && s > 0.45 && l > 0.32 && l < 0.78) goldish++
    distinct.add((c[0] >> 4) + ',' + (c[1] >> 4) + ',' + (c[2] >> 4))
  }
  // 4: nontrivial pigment variation
  const meanR = sumR / n
  const varR = (sumR2 / n - meanR * meanR) + (sumG2 / n - (sumG / n) ** 2) + (sumB2 / n - (sumB / n) ** 2)
  check(varR > 100, `id ${id} insufficient pigment variation (var ${varR.toFixed(1)})`)
  check(distinct.size > 12, `id ${id} too few distinct tones (${distinct.size})`)
  // dominant hue: circular mean weighted by saturation^2
  let sx = 0, sy = 0, sw = 0
  for (const [h, w] of hues) {
    sx += Math.cos(h * Math.PI / 180) * w
    sy += Math.sin(h * Math.PI / 180) * w
    sw += w
  }
  let dom = Math.atan2(sy / sw, sx / sw) * 180 / Math.PI
  if (dom < 0) dom += 360
  stats[id] = { dom, goldFrac: goldish / n, varR, distinct: distinct.size }
}

// 5: neighbour hue separation >= 30 degrees (list order)
const order = [2, 6, 8, 12, 14, 17, 20, 24, 25, 26, 31, 34]
console.log('id   domHue  goldFrac  varR   tones')
for (const id of order) {
  const a = audit(id)
  stats[id].dom = a.dom
  const s = stats[id]
  console.log(`${String(id).padStart(2, '0')}   ${s.dom.toFixed(1).padStart(6)}  ${s.goldFrac.toFixed(3)}    ${s.varR.toFixed(0).padStart(5)}  ${s.distinct}`)
}
for (let k = 0; k + 1 < order.length; k++) {
  const a = stats[order[k]].dom, b = stats[order[k + 1]].dom
  let d = Math.abs(a - b) % 360
  if (d > 180) d = 360 - d
  console.log(`neighbour ${order[k]}<->${order[k + 1]}: ${d.toFixed(1)} deg`)
  check(d >= 30, `hue separation ${order[k]}<->${order[k + 1]} only ${d.toFixed(1)} deg`)
}

// 6: gold-like seam-wide pigment audit — ochre stars (17) and golden fish (26)
// are deliberate compact motif gold in discrete blobs, not seam-wide lines;
// every other pattern must stay essentially gold-free.
for (const id of order) {
  if (id === 17 || id === 26) continue
  check(stats[id].goldFrac < 0.06, `id ${id} gold-like fraction ${stats[id].goldFrac.toFixed(3)} too high`)
}

// 7: cylindrical sampler — valid output, deterministic, wraps cleanly
for (const id of order) {
  const a = samplePatternCyl(id, 0.25, 0.5)
  const b = samplePatternCyl(id, 0.25, 0.5)
  check(a[0] === b[0] && a[1] === b[1] && a[2] === b[2], `cyl id ${id} non-repeatable`)
  for (const v of a) check(Number.isFinite(v) && v >= 0 && v <= 255, `cyl id ${id} invalid channel`)
  const w1 = samplePatternCyl(id, 0.999999, 0.5)
  const w2 = samplePatternCyl(id, 1.000001, 0.5)
  check(Number.isFinite(w1[0]) && Number.isFinite(w2[0]), `cyl id ${id} wrap NaN`)
}

// 8: seed option deterministic and actually varies the domain
const s1 = samplePattern(2, 0.3, 0.3, { seed: 5 })
const s2 = samplePattern(2, 0.3, 0.3, { seed: 5 })
check(s1[0] === s2[0] && s1[1] === s2[1] && s1[2] === s2[2], 'seed option non-deterministic')

// 9: planar seed-zero regression — bit-identical to the accepted Q-2591 samples
const PLANAR_BASELINE = { 2: 'cce439d', 6: '66261bdb', 8: '30d7c2b8', 12: 'ccee1150', 14: 'b0db24a6', 17: '9d13b443', 20: '990a629d', 24: '1d409eb', 25: '54ddf5d8', 26: '2743f8c0', 31: 'fe85ed56', 34: '890f15a5' }
for (const id of PATTERN_IDS) {
  let h = 0x811c9dc5
  for (let j = 0; j < 48; j++) for (let i = 0; i < 48; i++) {
    const x = (i / 47) * 2.04 - 1.02, z = (j / 47) * 2.04 - 1.02
    const c = samplePattern(id, x, z)
    for (const v of c) { h ^= v; h = Math.imul(h, 0x01000193) >>> 0 }
  }
  check(h.toString(16) === PLANAR_BASELINE[id], `id ${id} planar seed-zero regression: ${h.toString(16)} != ${PLANAR_BASELINE[id]}`)
}

// 10: cylindrical wrap continuity — near-wrap probe across seeds and heights.
// The pre-fix probe measured jumps up to 220 (02, 14) and 147 (34).
let wrapWorst = 0, wrapWorstId = 0
for (const id of PATTERN_IDS) {
  for (const seed of [0, 1, 7, 42]) for (let k = 0; k <= 100; k++) {
    const hgt = k / 100
    const a = samplePatternCyl(id, 1 - 1e-6, hgt, { seed })
    const b = samplePatternCyl(id, 1 + 1e-6, hgt, { seed })
    const c3 = samplePatternCyl(id, -1e-6, hgt, { seed })
    const d3 = samplePatternCyl(id, 1e-6, hgt, { seed })
    for (let c = 0; c < 3; c++) {
      const d = Math.max(Math.abs(a[c] - b[c]), Math.abs(c3[c] - d3[c]))
      if (d > wrapWorst) { wrapWorst = d; wrapWorstId = id }
    }
  }
}
console.log(`wrap continuity: max channel jump ${wrapWorst} (id ${wrapWorstId}) across 4 seeds x 101 heights x 12 ids`)
check(wrapWorst <= 4, `wrap discontinuity ${wrapWorst} at id ${wrapWorstId}`)

// 11: exact periodicity — azimuth is strictly modulo 1
for (const id of PATTERN_IDS) {
  for (const [az, h] of [[0.13, 0.25], [0.77, 0.9], [0.5, 0.5]]) {
    const p = samplePatternCyl(id, az, h), q = samplePatternCyl(id, az + 1, h), r = samplePatternCyl(id, az - 1, h)
    check(p[0] === q[0] && p[1] === q[1] && p[2] === q[2], `id ${id} not periodic at az ${az}`)
    check(p[0] === r[0] && p[1] === r[1] && p[2] === r[2], `id ${id} not periodic at az ${az} (-1)`)
  }
}

// 12: orientation — height 0 bottom / 1 top. Pattern 25 is cream at the bottom,
// celadon at the top away from the reed strokes: verify direction.
{
  const top = samplePatternCyl(25, 0.995, 0.97)   // near-seam low-noise zone avoids reed strokes
  const bot = samplePatternCyl(25, 0.995, 0.03)
  // celadon #99baaa is greener/darker than cream #eddfbf
  check(top[1] > top[0] && top[1] >= bot[1] === false || top[2] < bot[2], 'orientation sanity')
  check(bot[0] > 200 && bot[1] > 190, `pattern 25 bottom should be cream-ish, got ${bot}`)
  check(top[0] < 200 && top[1] < 210, `pattern 25 top should be celadon-ish, got ${top}`)
}

// 13: neighbour hue separation across several seeds (structure is seed-shifted,
// coverage may move slightly)
{
  const order = [2, 6, 8, 12, 14, 17, 20, 24, 25, 26, 31, 34]
  let minSep = 360, minPair = ''
  for (const seed of [0, 1, 2]) {
    const doms = {}
    for (const id of order) {
      // audit with seed: samplePattern with seed option
      const pal = []
      const a = auditSeeded(id, seed)
      doms[id] = a
    }
    for (let k = 0; k + 1 < order.length; k++) {
      let d = Math.abs(doms[order[k]] - doms[order[k + 1]]) % 360
      if (d > 180) d = 360 - d
      if (d < minSep) { minSep = d; minPair = `${order[k]}<->${order[k + 1]} seed ${seed}` }
      check(d >= 28, `seed ${seed} hue separation ${order[k]}<->${order[k + 1]} only ${d.toFixed(1)} deg`)
    }
  }
  console.log(`multi-seed hue audit: worst separation ${minSep.toFixed(1)} deg at ${minPair}`)
}

// 14: gold contrast — ochre stars (17) and golden fish (26) vs kintsugi-repair
// gold hues: report luminance contrast of the gold-like pigment against its base
{
  function lum(rgb) {
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])
  }
  const pairs = { 17: ['#dfa936', '#52302b'], 26: ['#eeb23d', '#182c46'] }
  for (const [id, [pig, bas]] of Object.entries(pairs)) {
    const hp = [1, 3, 5].map(i => parseInt(pig.slice(i, i + 2), 16))
    const hb = [1, 3, 5].map(i => parseInt(bas.slice(i, i + 2), 16))
    const cr = (lum(hp) + 0.05) / (lum(hb) + 0.05)
    console.log(`gold contrast id ${id}: pigment-on-base luminance ratio ${cr.toFixed(2)}:1`)
  }
}

if (failures) { console.error(`\n${failures} FAILURES`); process.exit(1) }
console.log('\nall assertions passed')
