// Q-2657: independent curved-vessel validation of the four fracture module generations.
// No actual vessel profiles exist in this repo (verified by search) — uses the
// representative lathe profile documented in Q-2629: r(z) = 0.55 + 0.45 sin(pi(0.15+0.75z)).
// Methods documented in REPORT.md. Independent primitives throughout.
import * as m2629 from '../Q-2628/breaks.mjs'       // exact pinned Q-2629 module (corrected)
import * as m2648 from '../Q-2648/shards-alt.mjs'
import * as m2650 from '../Q-2650/shards-refined.mjs'
import * as m2654 from '../Q-2654/shards-param.mjs'
import { writeFileSync } from 'node:fs'

const MODULES = { q2629: m2629, q2648: m2648, q2650: m2650, q2654: m2654 }
function profile(z) { return 0.55 + 0.45 * Math.sin(Math.PI * (0.15 + 0.75 * z)) }
function dprofile(z) { return (profile(z + 0.0005) - profile(z - 0.0005)) / 0.001 }
// local projection scales: planar x -> azimuth th = x*pi (half circumference mapped),
// planar y -> height z = (y+1)/2. World length per unit x: cs = r(z)*pi; per unit y: vs = 0.5*sqrt(1+r'^2)
function scales(z) {
  const cs = profile(z) * Math.PI
  const vs = 0.5 * Math.sqrt(1 + dprofile(z) ** 2)
  return { cs, vs }
}
function area(p) { let a = 0; for (let i = 0; i < p.length; i++) { const u = p[i], v = p[(i + 1) % p.length]; a += u[0] * v[1] - v[0] * u[1] } return a / 2 }
function per(p) { let s = 0; for (let i = 0; i < p.length; i++) { const u = p[i], v = p[(i + 1) % p.length]; s += Math.hypot(v[0] - u[0], v[1] - u[1]) } return s }

// vessel total surface area: integral 2 pi r(z) sqrt(1+r'^2) dz, height in z units times 2 (y in [-1,1] -> z in [0,1], dz = dy/2)
function vesselArea() {
  let s = 0
  const N = 2000
  for (let i = 0; i < N; i++) {
    const z = (i + 0.5) / N
    s += 2 * Math.PI * profile(z) * Math.sqrt(1 + dprofile(z) ** 2) * (1 / N)
  }
  return s // in z-height units; planar y-span 2 maps to z-span 1 so world height = 1 unit of z
}
const VTOT = vesselArea()

function analyzePiece(poly) {
  // piece-local projection at centroid height
  let cx = 0, cy = 0
  for (const p of poly) { cx += p[0]; cy += p[1] }
  cx /= poly.length; cy /= poly.length
  const z = Math.max(0, Math.min(1, (cy + 1) / 2))
  const { cs, vs } = scales(z)
  const jac = cs * vs // world area per planar area
  // projected min width: sample the width bottleneck direction-conservatively:
  // planar hydraulic width scaled by the MINIMUM directional scale is the safe bound;
  // we report the isotropic-mean estimate = planarWidth * sqrt(cs*vs) and the worst = planarWidth * min(cs,vs)
  const a = Math.abs(area(poly))
  const planarW = (2 * a) / per(poly)
  // projected corner angles: transform edge vectors by diag(cs, vs)
  let minProjCorner = 180
  for (let i = 0; i < poly.length; i++) {
    const p = poly[i], q = poly[(i + 1) % poly.length], o = poly[(i - 1 + poly.length) % poly.length]
    // local scale at the corner vertex height
    const zv = Math.max(0, Math.min(1, (p[1] + 1) / 2))
    const sc = scales(zv)
    const v1 = [(o[0] - p[0]) * sc.cs, (o[1] - p[1]) * sc.vs]
    const v2 = [(q[0] - p[0]) * sc.cs, (q[1] - p[1]) * sc.vs]
    const l1 = Math.hypot(...v1), l2 = Math.hypot(...v2)
    if (l1 < 1e-12 || l2 < 1e-12) continue
    const cosA = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
    const ang = Math.acos(Math.max(-1, Math.min(1, cosA)))
    const cross = v1[0] * v2[1] - v1[1] * v2[0]
    if (cross < 0) {
      const deg = (ang * 180) / Math.PI
      if (deg < minProjCorner) minProjCorner = deg
    }
  }
  return {
    z, planarW,
    projWmean: planarW * Math.sqrt(jac),
    projWmin: planarW * Math.min(cs, vs),
    projArea: a * jac,
    relProjArea: (a * jac) / VTOT,
    minProjCorner,
    planarArea: a,
  }
}

const RESOLUTIONS = [32, 64, 128]
const out = []
for (const id of m2629.BREAK_IDS) {
  for (const [name, mod] of Object.entries(MODULES)) {
    const L = mod.breakLayout(id)
    const pieces = L.pieces.map(analyzePiece)
    const areas = L.pieces.map((p) => Math.abs(area(p)))
    // usability: projected width vs radial mesh pitch at piece height
    const deg = {}
    for (const R of RESOLUTIONS) {
      let narrow = 0, sharp = 0
      for (const pc of pieces) {
        const pitch = (2 * Math.PI * profile(pc.z)) / R
        if (pc.projWmin < pitch) narrow++
        if (pc.minProjCorner < 5) sharp++
      }
      deg['r' + R] = { narrow, sharp, total: pieces.length }
    }
    const minRel = Math.min(...pieces.map((p) => p.relProjArea))
    out.push({
      id, module: name,
      pieces: pieces.length,
      planarMinW: +Math.min(...pieces.map((p) => p.planarW)).toFixed(4),
      projMinWmean: +Math.min(...pieces.map((p) => p.projWmean)).toFixed(4),
      projMinWmin: +Math.min(...pieces.map((p) => p.projWmin)).toFixed(4),
      projMinCorner: +Math.min(...pieces.map((p) => p.minProjCorner)).toFixed(1),
      minRelProjArea: +minRel.toFixed(5),
      ratio: +(Math.max(...areas) / Math.min(...areas)).toFixed(1),
      deg,
      // tiny-shard usability: fraction of pieces with relProjArea < 0.001 (0.1% of vessel surface)
      unusable: pieces.filter((p) => p.relProjArea < 0.001).length,
    })
  }
}
writeFileSync(new URL('./vessel-rows.json', import.meta.url), JSON.stringify(out, null, 1))
console.log('ROWS', out.length)
// compact per-id comparison printout
for (const id of m2629.BREAK_IDS) {
  const rows = out.filter((r) => r.id === id)
  const line = rows.map((r) => `${r.module}: pw${r.projMinWmean} pc${r.projMinCorner} rel${r.minRelProjArea} un${r.unusable} n64:${r.deg.r64.narrow}/${r.deg.r64.total}`).join(' | ')
  console.log('id' + String(id).padStart(2, '0'), line)
}

/* ---- seam compatibility at radial resolutions (independent) ----
// For each crack seam segment: projected world length vs local radial pitch.
// A seam piecewise-linear segment shorter than the pitch cannot be represented
// as a mesh edge at that resolution — counted as unrepresentable. */
let seamBadTotal = 0
const seamRows = []
for (const id of m2629.BREAK_IDS) {
  const L = m2654.breakLayout(id) // recommended candidate
  const row = { id }
  for (const R of RESOLUTIONS) {
    let short = 0, tot = 0
    // arrangement edges (junction-to-junction), not raw crack polyline samples
    for (const e of L.seams.edges) {
      if (e.kind !== 'crack') continue
      const a = L.seams.nodes[e.a], b = L.seams.nodes[e.b]
      const zm = Math.max(0, Math.min(1, (((a[1] + b[1]) / 2) + 1) / 2))
      const sc = scales(zm)
      const wlen = Math.hypot((b[0] - a[0]) * sc.cs, (b[1] - a[1]) * sc.vs)
      const pitch = (2 * Math.PI * profile(zm)) / R
      tot++
      if (wlen < pitch * 0.5) short++
    }
    row['r' + R] = { short, tot }
    if (R === 64) seamBadTotal += short
  }
  seamRows.push(row)
}
writeFileSync(new URL('./seam-rows.json', import.meta.url), JSON.stringify(seamRows, null, 1))
console.log('seam check done, r64 short segs total:', seamBadTotal)
