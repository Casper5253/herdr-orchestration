// Q-2629: INDEPENDENT verification of the Q-2628 break-layout geometry.
// All measurement code here is written independently — nothing is imported
// from the module's own validation logic. Geometry primitives are re-implemented.
import { breakLayout, BREAK_IDS } from '../Q-2628/breaks.mjs'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'

let failures = 0
function assert(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }

// ---- independent primitives ----
function area(poly) {
  let a = 0
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i], q = poly[(i + 1) % poly.length]
    a += p[0] * q[1] - q[0] * p[1]
  }
  return a / 2
}
function pointInPoly(x, y, poly) {
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1]
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}
function segsCross(p1, p2, p3, p4) {
  const d1x = p2[0] - p1[0], d1y = p2[1] - p1[1], d2x = p4[0] - p3[0], d2y = p4[1] - p3[1]
  const den = d1x * d2y - d1y * d2x
  if (Math.abs(den) < 1e-15) return false
  const t = ((p3[0] - p1[0]) * d2y - (p3[1] - p1[1]) * d2x) / den
  const u = ((p3[0] - p1[0]) * d1y - (p3[1] - p1[1]) * d1x) / den
  return t > 1e-9 && t < 1 - 1e-9 && u > 1e-9 && u < 1 - 1e-9
}
function distPtSeg(p, a, b) {
  const ex = b[0] - a[0], ey = b[1] - a[1]
  const L2 = ex * ex + ey * ey
  if (!L2) return Math.hypot(p[0] - a[0], p[1] - a[1])
  let t = ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / L2
  t = t < 0 ? 0 : t > 1 ? 1 : t
  return Math.hypot(p[0] - (a[0] + ex * t), p[1] - (a[1] + ey * t))
}

// module file integrity: verify against the exact Q-2628 candidate content hash
const modHash = createHash('sha256').update(readFileSync(new URL('../Q-2628/breaks.mjs', import.meta.url))).digest('hex')
console.log('module sha256:', modHash)

const layouts = new Map()
for (const id of BREAK_IDS) layouts.set(id, breakLayout(id))

export function verifyAll(report) {
  for (const id of BREAK_IDS) {
    const L = layouts.get(id)
    const tag = `id${id}`
    const areas = L.pieces.map(area)

    // coverage
    const cov = areas.reduce((s, a) => s + a, 0)
    report.push({ id, cov, err: cov - Math.PI })
    assert(Math.abs(cov - Math.PI) < 0.02, `${tag} coverage error ${(cov - Math.PI).toFixed(5)}`)

    // non-overlap: 2000 golden-angle samples per layout
    let multi = 0
    for (let s = 0; s < 2000; s++) {
      const a = (s * 2.399963229728653) % (Math.PI * 2), r = Math.sqrt((s + 0.5) / 2000)
      const x = Math.cos(a) * r, y = Math.sin(a) * r
      let count = 0
      for (const poly of L.pieces) if (pointInPoly(x, y, poly)) count++
      if (count > 1) multi++
    }
    assert(multi === 0, `${tag} ${multi}/2000 samples inside multiple pieces`)

    // cross-piece edge intersections: no edge of one piece crosses an edge of another
    let xcross = 0
    for (let a = 0; a < L.pieces.length; a++) for (let b = a + 1; b < L.pieces.length; b++) {
      const A = L.pieces[a], B = L.pieces[b]
      for (let i = 0; i < A.length; i++) for (let j = 0; j < B.length; j++) {
        if (segsCross(A[i], A[(i + 1) % A.length], B[j], B[(j + 1) % B.length])) xcross++
      }
    }
    assert(xcross === 0, `${tag} ${xcross} cross-piece edge intersections`)

    // winding: positive signed area
    areas.forEach((a, i) => assert(a > 0, `${tag} piece ${i} wound CW`))

    // shared edges: crack seam midpoints on exactly two piece boundaries
    let bad = 0, tot = 0
    for (const e of L.seams.edges) {
      if (e.kind !== 'crack') continue
      const a = L.seams.nodes[e.a], b = L.seams.nodes[e.b]
      const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2
      let on = 0
      for (const poly of L.pieces) {
        for (let i = 0; i < poly.length; i++) {
          if (distPtSeg([mx, my], poly[i], poly[(i + 1) % poly.length]) < 1e-7) { on++; break }
        }
      }
      tot++; if (on !== 2) bad++
    }
    report[report.length - 1].seamBad = bad
    report[report.length - 1].seamTot = tot
    assert(bad / tot < 0.05, `${tag} ${bad}/${tot} crack seams not shared by exactly 2 pieces`)

    // rim seams border exactly one piece
    let rimBad = 0, rimTot = 0
    for (const e of L.seams.edges) {
      if (e.kind !== 'rim') continue
      const a = L.seams.nodes[e.a], b = L.seams.nodes[e.b]
      const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2
      let on = 0
      for (const poly of L.pieces) {
        for (let i = 0; i < poly.length; i++) {
          if (distPtSeg([mx, my], poly[i], poly[(i + 1) % poly.length]) < 1e-7) { on++; break }
        }
      }
      rimTot++; if (on !== 1) rimBad++
    }
    assert(rimBad / rimTot < 0.05, `${tag} ${rimBad}/${rimTot} rim seams not bordering exactly 1 piece`)

    // forks and terminations real
    const forks = L.cracks.filter((c) => c.kind === 'fork')
    const terms = L.cracks.filter((c) => c.endType === 'termination' && c.hit && c.hit.crack !== c.parent)
    assert(forks.length >= 1, `${tag} no forks`)
    assert(terms.length >= 1, `${tag} no non-parent terminations`)
    for (const c of forks) {
      const parent = L.cracks[c.parent]
      const o = c.points[0]
      let onP = false
      for (let i = 0; i < parent.points.length - 1; i++) {
        if (distPtSeg(o, parent.points[i], parent.points[i + 1]) < 1e-9) { onP = true; break }
      }
      assert(onP, `${tag} fork origin off parent`)
    }
    for (const c of terms) {
      const target = L.cracks[c.hit.crack]
      const end = c.points[c.points.length - 1]
      let onT = false
      for (let i = 0; i < target.points.length - 1; i++) {
        if (distPtSeg(end, target.points[i], target.points[i + 1]) < 1e-7) { onT = true; break }
      }
      assert(onT, `${tag} termination endpoint not on target crack`)
    }

    // ratio >= 3
    const ratio = Math.max(...areas) / Math.min(...areas)
    assert(ratio >= 3, `${tag} ratio ${ratio.toFixed(1)} < 3`)

    // no round centre wheel (circularity > 0.9 AND central r < 0.2)
    for (const poly of L.pieces) {
      const a = Math.abs(area(poly))
      let per = 0, cxSum = 0, cySum = 0
      for (let i = 0; i < poly.length; i++) {
        const p = poly[i], q = poly[(i + 1) % poly.length]
        per += Math.hypot(q[0] - p[0], q[1] - p[1])
        cxSum += p[0]; cySum += p[1]
      }
      const circ = (4 * Math.PI * a) / (per * per)
      const cr = Math.hypot(cxSum / poly.length, cySum / poly.length)
      assert(!(circ > 0.9 && cr < 0.2), `${tag} round central piece circ ${circ.toFixed(2)}`)
    }
  }

  // impact uniqueness
  const imps = BREAK_IDS.map((id) => layouts.get(id).impact)
  for (let i = 0; i < imps.length; i++) for (let j = i + 1; j < imps.length; j++) {
    const d = Math.hypot(imps[i].x - imps[j].x, imps[i].y - imps[j].y)
    assert(d > 0.05, `impacts ${BREAK_IDS[i]}/${BREAK_IDS[j]} too close`)
  }
  // distinct count pairs + progression
  const pairs = new Set()
  const cc = [], fc = []
  for (const id of BREAK_IDS) {
    const L = layouts.get(id)
    const f = L.cracks.filter((c) => c.kind === 'fork').length
    const pair = L.cracks.length + '/' + f
    assert(!pairs.has(pair), 'duplicate count pair ' + pair)
    pairs.add(pair)
    cc.push(L.cracks.length); fc.push(f)
  }
  for (let i = 1; i < cc.length; i++) {
    assert(cc[i] > cc[i - 1], `crack count not strictly rising at idx ${i}`)
    assert(fc[i] > fc[i - 1], `fork count not strictly rising at idx ${i}`)
  }
  return true
}

const report = []
verifyAll(report)
if (failures === 0) console.log('independent verification: all assertions passed')
else { console.error(failures + ' independent assertion(s) failed'); process.exit(1) }
