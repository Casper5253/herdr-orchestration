// Q-2648: comparison + independent validation of the bounded-shard alternative
// vs the exact Q-2628/2629 module (which is unchanged byte-identical).
import * as orig from '../Q-2628/breaks.mjs'
import * as alt from './shards-alt.mjs'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'

let failures = 0
function assert(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }
function area(poly) {
  let a = 0
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i], q = poly[(i + 1) % poly.length]
    a += p[0] * q[1] - q[0] * p[1]
  }
  return a / 2
}
function per(poly) {
  let s = 0
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i], q = poly[(i + 1) % poly.length]
    s += Math.hypot(q[0] - p[0], q[1] - p[1])
  }
  return s
}
function metrics(L) {
  let minWidth = Infinity, minCornerDeg = 180, acute = 0
  for (const poly of L.pieces) {
    const a = Math.abs(area(poly))
    const w = (2 * a) / per(poly)
    if (w < minWidth) minWidth = w
    for (let i = 0; i < poly.length; i++) {
      const p = poly[i], q = poly[(i + 1) % poly.length], o = poly[(i - 1 + poly.length) % poly.length]
      const v1 = [o[0] - p[0], o[1] - p[1]], v2 = [q[0] - p[0], q[1] - p[1]]
      const l1 = Math.hypot(...v1), l2 = Math.hypot(...v2)
      if (l1 < 1e-9 || l2 < 1e-9) continue
      const cosA = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
      const ang = Math.acos(Math.max(-1, Math.min(1, cosA)))
      const cross = v1[0] * v2[1] - v1[1] * v2[0]
      if (cross < 0) {
        const deg = (ang * 180) / Math.PI
        if (deg < minCornerDeg) minCornerDeg = deg
        if (deg < 15) acute++
      }
    }
  }
  return { minWidth, minCornerDeg, acute }
}
// vessel projection: min width scaled by worst local stretch
function vesselProfile(z) { return 0.55 + 0.45 * Math.sin(Math.PI * (0.15 + 0.75 * z)) }
function projMinWidth(L, planarWidth) {
  // conservative: width shrinks by up to the max anisotropy at the belly
  let worst = 0
  for (const poly of L.pieces) {
    let cySum = 0
    for (const p of poly) cySum += p[1]
    const z = (cySum / poly.length + 1) / 2
    const r = vesselProfile(z)
    const drdz = Math.abs((vesselProfile(z + 0.001) - vesselProfile(z - 0.001)) / 0.002)
    const cs = r * Math.PI, vs = 0.5 * Math.sqrt(1 + drdz * drdz)
    const ratio = Math.max(cs, vs) / Math.min(cs, vs)
    if (ratio > worst) worst = ratio
  }
  return { projWidth: planarWidth / worst, worstStretch: worst }
}

console.log('alt module sha256:', createHash('sha256').update(readFileSync(new URL('./shards-alt.mjs', import.meta.url))).digest('hex'))
console.log('orig module sha256:', createHash('sha256').update(readFileSync(new URL('../Q-2628/breaks.mjs', import.meta.url))).digest('hex'))

const rows = []
for (const id of orig.BREAK_IDS) {
  const Lo = orig.breakLayout(id)
  const La = alt.breakLayout(id)
  const mo = metrics(Lo), ma = metrics(La)
  const po = projMinWidth(Lo, mo.minWidth), pa = projMinWidth(La, ma.minWidth)
  rows.push({
    id,
    origWidth: +mo.minWidth.toFixed(4), altWidth: +ma.minWidth.toFixed(4),
    origCorner: +mo.minCornerDeg.toFixed(1), altCorner: +ma.minCornerDeg.toFixed(1),
    origAcute: mo.acute, altAcute: ma.acute,
    origProjWidth: +po.projWidth.toFixed(4), altProjWidth: +pa.projWidth.toFixed(4),
    pieces: La.pieces.length, cracks: La.cracks.length,
    forks: La.cracks.filter((c) => c.kind === 'fork').length,
    terms: La.cracks.filter((c) => c.endType === 'termination' && c.hit && c.hit.crack !== c.parent).length,
    ratio: +(Math.max(...La.pieces.map(area)) / Math.min(...La.pieces.map(area))).toFixed(1),
    impactR: +La.impact.r.toFixed(2), salt: La.salt,
  })
}
console.log('ROWS ' + JSON.stringify(rows))

/* ---- independent validation of the alternative ---- */
function pointInPoly(x, y, poly) {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1]
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}
function distPtSeg(p, a, b) {
  const ex = b[0] - a[0], ey = b[1] - a[1]
  const L2 = ex * ex + ey * ey
  if (!L2) return Math.hypot(p[0] - a[0], p[1] - a[1])
  let t = ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / L2
  t = t < 0 ? 0 : t > 1 ? 1 : t
  return Math.hypot(p[0] - (a[0] + ex * t), p[1] - (a[1] + ey * t))
}
const layouts = new Map()
for (const id of alt.BREAK_IDS) layouts.set(id, alt.breakLayout(id))
for (const id of alt.BREAK_IDS) {
  const L = layouts.get(id)
  const tag = 'alt-id' + id
  // determinism
  const L2 = alt.breakLayout(id)
  assert(JSON.stringify(L.pieces) === JSON.stringify(L2.pieces), tag + ' not deterministic')
  // coverage
  const areas = L.pieces.map(area)
  const cov = areas.reduce((s, a) => s + a, 0)
  assert(Math.abs(cov - Math.PI) < 0.02, `${tag} coverage err ${(cov - Math.PI).toFixed(4)}`)
  areas.forEach((a, i) => assert(a > 0, `${tag} piece ${i} CW`))
  // non-overlap
  let multi = 0
  for (let s = 0; s < 1500; s++) {
    const ang = (s * 2.399963229728653) % (Math.PI * 2), r = Math.sqrt((s + 0.5) / 1500)
    let count = 0
    for (const poly of L.pieces) if (pointInPoly(Math.cos(ang) * r, Math.sin(ang) * r, poly)) count++
    if (count > 1) multi++
  }
  assert(multi === 0, `${tag} ${multi} overlapping samples`)
  // seams shared
  let bad = 0, tot = 0
  for (const e of L.seams.edges) {
    if (e.kind !== 'crack') continue
    const a = L.seams.nodes[e.a], b = L.seams.nodes[e.b]
    const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    let on = 0
    for (const poly of L.pieces) {
      for (let i = 0; i < poly.length; i++) {
        if (distPtSeg(m, poly[i], poly[(i + 1) % poly.length]) < 1e-7) { on++; break }
      }
    }
    tot++; if (on !== 2) bad++
  }
  assert(bad === 0, `${tag} ${bad}/${tot} seams not exactly 2-piece shared`)
  // forks/terms real, ratio, progression invariants
  assert(L.cracks.filter((c) => c.kind === 'fork').length >= 1, tag + ' no fork')
  assert(L.cracks.filter((c) => c.endType === 'termination' && c.hit && c.hit.crack !== c.parent).length >= 1, tag + ' no termination')
  assert(Math.max(...areas) / Math.min(...areas) >= 3, tag + ' ratio < 3')
}
// distinct impacts / pairs / progression
const imps = alt.BREAK_IDS.map((id) => layouts.get(id).impact)
for (let i = 0; i < imps.length; i++) for (let j = i + 1; j < imps.length; j++) {
  assert(Math.hypot(imps[i].x - imps[j].x, imps[i].y - imps[j].y) > 0.05, 'impact collision')
}
const cc = [], fc = [], pairs = new Set()
for (const id of alt.BREAK_IDS) {
  const L = layouts.get(id)
  const f = L.cracks.filter((c) => c.kind === 'fork').length
  assert(!pairs.has(L.cracks.length + '/' + f), 'dup count pair')
  pairs.add(L.cracks.length + '/' + f)
  cc.push(L.cracks.length); fc.push(f)
}
for (let i = 1; i < cc.length; i++) {
  assert(cc[i] > cc[i - 1], 'crack progression broken')
  assert(fc[i] > fc[i - 1], 'fork progression broken')
}
if (failures === 0) console.log('alt independent validation: all passed')
else { console.error(failures + ' failed'); process.exit(1) }
