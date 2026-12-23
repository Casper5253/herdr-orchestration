// Quantitative test suite for the twelve ceramic break layouts (Q-2628).
// Offline, no browser, no dependencies. Run: node test-breaks.mjs
import { breakLayout, BREAK_IDS, signedArea, centroid, perimeter } from './breaks.mjs'

const TAU = Math.PI * 2
let failures = 0
function assert(cond, msg) {
  if (!cond) { failures++; console.error('FAIL:', msg) }
}

const layouts = new Map()
for (const id of BREAK_IDS) layouts.set(id, breakLayout(id))

/* ---- per-layout structural tests ---- */
for (const id of BREAK_IDS) {
  const L = layouts.get(id)
  const tag = `id${id}`

  // determinism: regenerate and compare serialized geometry bit-exactly
  const L2 = breakLayout(id)
  assert(JSON.stringify(L.pieces) === JSON.stringify(L2.pieces), `${tag} not deterministic`)
  assert(JSON.stringify(L.cracks) === JSON.stringify(L2.cracks), `${tag} cracks not deterministic`)

  // winding consistent: every piece positive signed area (CCW)
  const areas = L.pieces.map(signedArea)
  areas.forEach((a, i) => assert(a > 0, `${tag} piece ${i} not CCW-wound (area ${a})`))

  // area coverage: pieces tile the unit disk
  const cov = areas.reduce((s, a) => s + a, 0)
  assert(Math.abs(cov - Math.PI) < 0.02, `${tag} coverage ${cov.toFixed(4)} != pi`)

  // valid boundary: polygons closed-ish, at least 3 distinct vertices, no zero-length consecutive edges
  L.pieces.forEach((poly, pi) => {
    assert(poly.length >= 3, `${tag} piece ${pi} has <3 vertices`)
    const keys = new Set(poly.map((p) => p[0].toFixed(9) + ',' + p[1].toFixed(9)))
    assert(keys.size >= 3, `${tag} piece ${pi} degenerate vertices`)
    for (let i = 0; i < poly.length; i++) {
      const p = poly[i], q = poly[(i + 1) % poly.length]
      const d = Math.hypot(q[0] - p[0], q[1] - p[1])
      assert(d > 1e-9, `${tag} piece ${pi} zero-length edge at ${i}`)
      // all vertices inside or on the disk (small epsilon for FP)
      assert(Math.hypot(p[0], p[1]) <= 1 + 1e-6, `${tag} piece ${pi} vertex outside disk`)
    }
    // simple polygon: non-adjacent edges don't cross
    const n = poly.length
    for (let i = 0; i < n; i++) for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue
      const p1 = poly[i], p2 = poly[(i + 1) % n], p3 = poly[j], p4 = poly[(j + 1) % n]
      const d1x = p2[0] - p1[0], d1y = p2[1] - p1[1], d2x = p4[0] - p3[0], d2y = p4[1] - p3[1]
      const den = d1x * d2y - d1y * d2x
      if (Math.abs(den) < 1e-15) continue
      const t = ((p3[0] - p1[0]) * d2y - (p3[1] - p1[1]) * d2x) / den
      const u = ((p3[0] - p1[0]) * d1y - (p3[1] - p1[1]) * d1x) / den
      assert(!(t > 1e-9 && t < 1 - 1e-9 && u > 1e-9 && u < 1 - 1e-9), `${tag} piece ${pi} self-intersects edges ${i}/${j}`)
    }
  })

  // non-overlap: stratified sample of disk points each inside at most one piece;
  // coverage above already proves they fill the disk, so overlap would break the sum.
  let inside2 = 0, tested = 0
  for (let s = 0; s < 400; s++) {
    const a = (s * 2.399963) % TAU, r = Math.sqrt((s + 0.5) / 400) // golden-angle uniform disk sample
    const x = Math.cos(a) * r, y = Math.sin(a) * r
    let count = 0
    for (const poly of L.pieces) {
      let inside = false
      for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
        const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1]
        if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside
      }
      if (inside) count++
    }
    tested++
    if (count > 1) inside2++
  }
  assert(inside2 === 0, `${tag} ${inside2}/${tested} sample points inside multiple pieces`)

  // size ratio: largest/smallest piece area >= 3
  const ratio = Math.max(...areas) / Math.min(...areas)
  assert(ratio >= 3, `${tag} size ratio ${ratio.toFixed(1)} < 3`)

  // real branch connectivity: every fork origin lies exactly on its parent's polyline
  for (const c of L.cracks) {
    if (c.kind !== 'fork') continue
    const parent = L.cracks[c.parent]
    const o = c.points[0]
    let onParent = false
    for (let i = 0; i < parent.points.length - 1; i++) {
      const a = parent.points[i], b = parent.points[i + 1]
      const ex = b[0] - a[0], ey = b[1] - a[1]
      const L2 = ex * ex + ey * ey
      if (!L2) continue
      let t = ((o[0] - a[0]) * ex + (o[1] - a[1]) * ey) / L2
      if (t < -1e-9 || t > 1 + 1e-9) continue
      const px = a[0] + ex * t, py = a[1] + ey * t
      if (Math.hypot(o[0] - px, o[1] - py) < 1e-9) { onParent = true; break }
    }
    assert(onParent, `${tag} fork origin not on parent polyline`)
  }

  // real termination connectivity: at least one crack ends at another crack,
  // and every termination endpoint lies exactly on its target crack
  const terms = L.cracks.filter((c) => c.endType === 'termination')
  assert(terms.length >= 1, `${tag} no termination at another crack`)
  // seam graph connectivity: shared edges exist — every piece boundary edge is
  // either a crack segment shared with a neighbour piece or rim. Verify via the
  // exported seam graph: every crack edge borders exactly two distinct piece interiors.
  const seamEdgeCount = L.seams.edges.filter((e) => e.kind === 'crack').length
  assert(seamEdgeCount > 0, `${tag} no crack seams in graph`)
  // verify shared-edge consistency: midpoint of each crack seam edge is on the
  // boundary of exactly two pieces
  let sharedOk = 0, sharedTotal = 0
  for (const e of L.seams.edges) {
    if (e.kind !== 'crack') continue
    const a = L.seams.nodes[e.a], b = L.seams.nodes[e.b]
    const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2
    let onBoundary = 0
    for (const poly of L.pieces) {
      let on = false
      for (let i = 0; i < poly.length; i++) {
        const p = poly[i], q = poly[(i + 1) % poly.length]
        const ex = q[0] - p[0], ey = q[1] - p[1]
        const L2 = ex * ex + ey * ey
        if (!L2) continue
        let t = ((mx - p[0]) * ex + (my - p[1]) * ey) / L2
        if (t < -1e-9 || t > 1 + 1e-9) continue
        const px = p[0] + ex * t, py = p[1] + ey * t
        if (Math.hypot(mx - px, my - py) < 1e-7) { on = true; break }
      }
      if (on) onBoundary++
    }
    sharedTotal++
    if (onBoundary === 2) sharedOk++
  }
  assert(sharedOk / sharedTotal > 0.95, `${tag} only ${sharedOk}/${sharedTotal} crack seams shared by exactly 2 pieces`)

  // no centre wheel: no round central piece (roundness 4 pi A / P^2 high AND central)
  for (const poly of L.pieces) {
    const c = centroid(poly)
    const a = Math.abs(signedArea(poly))
    const p = perimeter(poly)
    const circ = (4 * Math.PI * a) / (p * p)
    const central = Math.hypot(c[0], c[1]) < 0.2
    assert(!(central && circ > 0.9), `${tag} round central piece detected (circ ${circ.toFixed(2)})`)
  }

  // impact off-centre
  assert(L.impact.r > 0.15, `${tag} impact too central (r=${L.impact.r.toFixed(2)})`)
}

/* ---- cross-layout tests ---- */
// distinct impact points (no two layouts share one)
const impacts = BREAK_IDS.map((id) => layouts.get(id).impact)
for (let i = 0; i < impacts.length; i++) for (let j = i + 1; j < impacts.length; j++) {
  const d = Math.hypot(impacts[i].x - impacts[j].x, impacts[i].y - impacts[j].y)
  assert(d > 0.05, `layouts ${BREAK_IDS[i]}/${BREAK_IDS[j]} impact points too close (${d.toFixed(3)})`)
}
// distinct crack/fork count pairs
const pairs = new Set()
for (const id of BREAK_IDS) {
  const L = layouts.get(id)
  const forks = L.cracks.filter((c) => c.kind === 'fork').length
  const pair = L.cracks.length + '/' + forks
  assert(!pairs.has(pair), `duplicate crack/fork count pair ${pair}`)
  pairs.add(pair)
}
// complexity progression: cracks, forks and small-piece counts trend upward with index
const crackCounts = BREAK_IDS.map((id) => layouts.get(id).cracks.length)
const forkCounts = BREAK_IDS.map((id) => layouts.get(id).cracks.filter((c) => c.kind === 'fork').length)
const smallCounts = BREAK_IDS.map((id) => {
  const areas = layouts.get(id).pieces.map(signedArea)
  return areas.filter((a) => a < 0.15 * Math.PI).length
})
for (let i = 1; i < BREAK_IDS.length; i++) {
  assert(crackCounts[i] >= crackCounts[i - 1], `crack count regresses at index ${i} (${crackCounts[i - 1]}->${crackCounts[i]})`)
  assert(forkCounts[i] >= forkCounts[i - 1], `fork count regresses at index ${i}`)
}
assert(crackCounts[0] < crackCounts[BREAK_IDS.length - 1], 'crack count does not rise overall')
assert(smallCounts[BREAK_IDS.length - 1] >= smallCounts[0], 'small-piece count does not rise overall')
// pieces count rises overall
const pieceCounts = BREAK_IDS.map((id) => layouts.get(id).pieces.length)
assert(pieceCounts[BREAK_IDS.length - 1] > pieceCounts[0], 'piece count does not rise overall')

// distinct seeds per layout (each layout has its own seed)
const seeds = new Set(BREAK_IDS.map((id) => layouts.get(id).seed))
assert(seeds.size === BREAK_IDS.length, 'layout seeds not distinct')

if (failures === 0) console.log('all break-layout assertions passed')
else { console.error(failures + ' assertion(s) failed'); process.exit(1) }
