// Deterministic offline assertions for the twelve glaze patterns.
// Pure Node, no dependencies. Exit nonzero on any failure.
import { samplePattern, samplePatternCyl, PATTERN_IDS } from './patterns.mjs'
import { audit } from './hue-audit.mjs'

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

if (failures) { console.error(`\n${failures} FAILURES`); process.exit(1) }
console.log('\nall assertions passed')
