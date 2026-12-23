// Q-2628 — twelve believable seeded ceramic break layouts (Kintsugi breakage
// geometry). Pure ES module, no dependencies, no Three.js/DOM.
//
// breakLayout(id) -> deterministic break layout of one piece inside the
// normalized planar disk (unit radius, centred at origin):
//   {
//     id, seed, impact: { x, y, r, theta },
//     cracks: [{ points: [[x,y],...], kind, parent, start, end }],   // polylines
//     pieces: [ [[x,y],...], ... ],     // CCW-wound polygons, rim arcs pre-subdivided
//     seams: { nodes, edges },          // shared seam graph (see below)
//     stats: { ... }
//   }
//
// Generation model: an off-centre impact point (often near the rim) radiates a
// few long primary cracks; fork cracks branch off existing cracks at exact
// on-crack points; any crack that meets another crack terminates there in a
// T-junction. No crack crossings. Pieces are the faces of the resulting planar
// arrangement, extracted by consistent half-edge walking — every piece polygon
// is wound counter-clockwise (positive signed area).
//
// Determinism: everything derives from the layout seed via a mulberry32 PRNG.
// Constraint violations regenerate with incrementing salt — the salt sequence
// is fixed, so output is fully deterministic.

const TAU = Math.PI * 2

function mulberry32(seed) {
  let a = seed >>> 0
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/* ---------------- crack propagation ---------------- */

// Propagate one crack from `start` in initial direction `dir0`.
// existing: array of crack objects with .points polylines to collide against.
// ignoreIdx/-range: crack index + point count to ignore near the start (the
// parent chain around a fork origin). Returns { points, endType, hit } where
// endType is 'rim' or 'termination', hit = { crack, segIdx, t, point } for
// terminations.
function propagate(start, dir0, rng, existing, ignore, ds = 0.025, wobble = 0.04, maxSteps = 400, seek = null) {
  const pts = [[start[0], start[1]]]
  let dir = dir0
  let x = start[0], y = start[1]
  const snap = 0.045
  // cracks passing within snap of the start are the ones this crack is attached
  // to at its origin (its parent, or siblings sharing the impact point); hits on
  // those very close to the start are not real terminations. Unrelated cracks
  // are never excluded: crossing one is always a true termination.
  const attached = new Set()
  for (let ci = 0; ci < existing.length; ci++) {
    const cp = existing[ci].points
    for (let si = 0; si < cp.length - 1; si++) {
      const ax = cp[si][0], ay = cp[si][1], bx = cp[si + 1][0], by = cp[si + 1][1]
      const ex = bx - ax, ey = by - ay
      const L2 = ex * ex + ey * ey
      if (!L2) continue
      let tt = ((start[0] - ax) * ex + (start[1] - ay) * ey) / L2
      tt = tt < 0 ? 0 : tt > 1 ? 1 : tt
      const px = ax + ex * tt, py = ay + ey * tt
      if ((start[0] - px) * (start[0] - px) + (start[1] - py) * (start[1] - py) < 1e-12) { attached.add(ci); break }
    }
  }
  for (let step = 0; step < maxSteps; step++) {
    dir += (rng() - 0.5) * wobble
    if (seek) {
      const want = Math.atan2(seek[1] - y, seek[0] - x)
      let dd = ((want - dir) % TAU + TAU) % TAU
      if (dd > Math.PI) dd -= TAU
      dir += dd * 0.45
    }
    // hard cap on curl: cracks bend but never curl back toward their origin
    // direction — prevents self-crossing spirals (physically impossible: the
    // material there is already separated)
    let dev = ((dir - dir0) % TAU + TAU) % TAU
    if (dev > Math.PI) dev -= TAU
    const cap = seek ? 2.6 : 0.85
    if (dev > cap) dir = dir0 + cap
    else if (dev < -cap) dir = dir0 - cap
    const nx = x + Math.cos(dir) * ds
    const ny = y + Math.sin(dir) * ds
    // rim crossing: interpolate the segment onto the unit circle
    const r2 = nx * nx + ny * ny
    if (r2 >= 1) {
      const x0 = x, y0 = y, dx = nx - x0, dy = ny - y0
      // solve |p0 + t d| = 1 for t in (0,1]
      const a = dx * dx + dy * dy
      const b = 2 * (x0 * dx + y0 * dy)
      const c = x0 * x0 + y0 * y0 - 1
      const disc = b * b - 4 * a * c
      const t = a > 0 && disc >= 0 ? (-b + Math.sqrt(disc)) / (2 * a) : 1
      const rimPt = [x0 + dx * Math.min(1, Math.max(0, t)), y0 + dy * Math.min(1, Math.max(0, t))]
      // merge into a nearby existing rim endpoint: two cracks reaching the rim
      // at (nearly) one point meet there instead of carving a micro sliver
      for (const ec of existing) {
        const ep = ec.points[ec.points.length - 1]
        if (Math.hypot(ep[0], ep[1]) > 0.98) {
          const ddx = ep[0] - rimPt[0], ddy = ep[1] - rimPt[1]
          if (ddx * ddx + ddy * ddy < 0.045 * 0.045) { rimPt[0] = ep[0]; rimPt[1] = ep[1]; break }
        }
      }
      pts.push(rimPt)
      return { points: pts, endType: 'rim', hit: null }
    }
    // collision with existing cracks -> terminate on the nearest segment.
    // probe the step midpoint as well as its end so a fast crossing cannot
    // tunnel through the snap zone in one step.
    let best = null
    const probes = [[nx, ny], [(x + nx) / 2, (y + ny) / 2]]
    const stepDx = nx - x, stepDy = ny - y
    for (let ci = 0; ci < existing.length; ci++) {
      const cp = existing[ci].points
      for (let si = 0; si < cp.length - 1; si++) {
        const ax = cp[si][0], ay = cp[si][1], bx = cp[si + 1][0], by = cp[si + 1][1]
        const ex = bx - ax, ey = by - ay
        const L2 = ex * ex + ey * ey
        if (!L2) continue
        // exact crossing: a crack physically crossing another terminates there
        const den = stepDx * ey - stepDy * ex
        if (Math.abs(den) > 1e-15) {
          const tt = ((ax - x) * ey - (ay - y) * ex) / den
          const uu = ((ax - x) * stepDy - (ay - y) * stepDx) / den
          if (tt > 1e-9 && tt <= 1 && uu > 1e-9 && uu < 1 - 1e-9) {
            const px = x + stepDx * tt, py = y + stepDy * tt
            const osx = px - start[0], osy = py - start[1]
            if (!(osx * osx + osy * osy < 0.02 * 0.02)) {
              best = { d2: 0, crack: ci, segIdx: si, t: uu, point: [px, py] }
              break
            }
          }
        }
        for (const [qx, qy] of probes) {
          let tt = ((qx - ax) * ex + (qy - ay) * ey) / L2
          tt = tt < 0 ? 0 : tt > 1 ? 1 : tt
          const px = ax + ex * tt, py = ay + ey * tt
          const d2 = (qx - px) * (qx - px) + (qy - py) * (qy - py)
          if (step >= 4 && d2 < snap * snap && (!best || d2 < best.d2)) {
            const osx = px - start[0], osy = py - start[1]
            if (osx * osx + osy * osy >= 0.02 * 0.02) best = { d2, crack: ci, segIdx: si, t: tt, point: [px, py] }
          }
        }
      }
    }
    if (best) {
      // merge into a nearby existing junction/endpoint on the target crack
      // (cracks that meet at the same point) — avoids degenerate micro edges
      const cp = existing[best.crack].points
      for (let vi = 0; vi < cp.length; vi++) {
        const dx = cp[vi][0] - best.point[0], dy = cp[vi][1] - best.point[1]
        if (dx * dx + dy * dy < 0.05 * 0.05) {
          best.point = [cp[vi][0], cp[vi][1]]
          best.merged = true
          break
        }
      }
      pts.push(best.point)
      return { points: pts, endType: 'termination', hit: best }
    }
    pts.push([nx, ny])
    x = nx; y = ny
  }
  // ran out of steps inside the disk: extend straight to rim along last dir
  const r = Math.hypot(x, y) || 1
  pts.push([x / r, y / r])
  return { points: pts, endType: 'rim', hit: null }
}

// Constructive aimed fork: a slightly bowed, wobbling crack path from origin
// that ends exactly on a vertex of the target crack — physically a crack that
// runs into an existing fracture and stops. Deterministic given the rng state.
function constructiveFork(origin, target, rng) {
  const dx = target[0] - origin[0], dy = target[1] - origin[1]
  const dist = Math.hypot(dx, dy)
  const nSteps = Math.max(3, Math.round(dist / 0.025))
  const px = -dy, py = dx
  const pl = Math.hypot(px, py) || 1
  const bulge = (rng() - 0.5) * 0.18 * dist
  const pts = [[origin[0], origin[1]]]
  for (let i = 1; i < nSteps; i++) {
    const t = i / nSteps
    const bow = bulge * 4 * t * (1 - t) / dist
    const wob = (rng() - 0.5) * 0.01
    pts.push([
      origin[0] + dx * t + (px / pl) * (bow + wob) * dist,
      origin[1] + dy * t + (py / pl) * (bow + wob) * dist,
    ])
  }
  pts.push([target[0], target[1]])
  return pts
}

// Split crack polyline `points` at projection on segment segIdx with param t;
// returns [newPoints, exactPoint] — inserts the split point in place.
function splitAt(points, segIdx, t, point) {
  const out = points.slice(0, segIdx + 1).concat([point], points.slice(segIdx + 1))
  return out
}

/* ---------------- layout generation ---------------- */

export const BREAK_IDS = [2, 6, 8, 12, 14, 17, 20, 24, 25, 26, 31, 34]

// Per-level generation targets: complexity strictly rises first -> twelfth.
// total cracks = 3 + idx, forks = 1 + idx, impact radius/angle per-index base
// jittered by the seeded rng.
function levelTargets(idx) {
  const total = 3 + idx
  const forks = 1 + idx
  return { total, forks, primary: total - forks, minSmall: Math.ceil(idx / 3) }
}

function generate(id, idx, seed, params) {
  const P = Object.assign({}, DEFAULT_PARAMS, params || {})
  for (let salt = 0; salt < 6000; salt++) {
    const rng = mulberry32((seed ^ (salt * 0x9E3779B9)) >>> 0)
    const T = levelTargets(idx)
    // impact point: off-centre, often near rim; unique angular base per index
    // well separated across the twelve, radius jittered but always off-centre
    const theta = (idx / 12) * TAU + (rng() - 0.5) * 0.35
    const rImpact = P.rBase + rng() * P.rSpread + (idx % 3) * P.rIdx
    const imp = [Math.cos(theta) * rImpact, Math.sin(theta) * rImpact]
    const cracks = []
    // primary cracks fan out from the impact point
    const inward = theta + Math.PI // from impact toward disk centre
    // primary cracks fan into the disk across a ~150-degree arc around inward:
    // believable for a rim impact, and long enough to reach the far rim
    const used = []
    for (let p = 0; p < T.primary; p++) {
      const frac = T.primary === 1 ? 0 : (p / (T.primary - 1) - 0.5)
      let dir = inward + frac * P.fan + (rng() - 0.5) * 0.4
      const res = propagate(imp, dir, rng, cracks, null)
      cracks.push({ points: res.points, kind: 'primary', parent: -1, startType: 'impact', endType: res.endType, hit: res.hit })
      used.push(dir)
    }
    // fork cracks: start at an exact point on an existing crack, angled off it
    for (let f = 0; f < T.forks; f++) {
      // choose parent among existing cracks with enough length
      let parentIdx = -1, segI = 0, segT = 0, origin = null, tries = 0
      while (tries++ < 160) {
        const ci = Math.floor(rng() * cracks.length)
        const cp = cracks[ci].points
        if (cp.length < 4) continue
        segI = 1 + Math.floor(rng() * (cp.length - 3))
        segT = 0.2 + rng() * 0.6
        const ax = cp[segI][0], ay = cp[segI][1], bx = cp[segI + 1][0], by = cp[segI + 1][1]
        origin = [ax + (bx - ax) * segT, ay + (by - ay) * segT]
        // don't fork too close to the impact, and only where no other crack
        // passes nearby — a fork needs clear material to emanate into
        if (Math.hypot(origin[0] - imp[0], origin[1] - imp[1]) > 0.12) {
          let clear = true
          for (let oc = 0; oc < cracks.length && clear; oc++) {
            if (oc === ci) continue
            const op = cracks[oc].points
            for (let os = 0; os < op.length - 1; os++) {
              const ex = op[os + 1][0] - op[os][0], ey = op[os + 1][1] - op[os][1]
              const L2 = ex * ex + ey * ey
              if (!L2) continue
              let tt = ((origin[0] - op[os][0]) * ex + (origin[1] - op[os][1]) * ey) / L2
              tt = tt < 0 ? 0 : tt > 1 ? 1 : tt
              const px = op[os][0] + ex * tt, py = op[os][1] + ey * tt
              if ((origin[0] - px) * (origin[0] - px) + (origin[1] - py) * (origin[1] - py) < 0.04 * 0.04) { clear = false; break }
            }
          }
          if (clear) { parentIdx = ci; break }
        }
      }
      if (parentIdx < 0) continue
      let seekPt = null, aimTarget = null
      const parent = cracks[parentIdx]
      const pa = parent.points[segI], pb = parent.points[segI + 1]
      const pdir = Math.atan2(pb[1] - pa[1], pb[0] - pa[0])
      const side = rng() < 0.5 ? 1 : -1
      let fdir = pdir + side * (0.5 + rng() * 0.9)
      // roughly half of forks are aimed across the body toward another crack,
      // so true terminations at another crack happen naturally
      if (cracks.length > 1) {
        // aim at the nearest point of another crack: short believable fork
        // bridges rather than crossing the whole vessel body
        let bestAim = null, fallbackAim = null
        for (let tc = 0; tc < cracks.length; tc++) {
          if (tc === parentIdx) continue
          const tp = cracks[tc].points
          for (let vi = 0; vi < tp.length; vi++) {
            const dx = tp[vi][0] - origin[0], dy = tp[vi][1] - origin[1]
            const d2 = dx * dx + dy * dy
            // generation-side angle feasibility: only aim where the fork can
            // leave the parent at a non-needle angle (bounded shard constraint)
            const adir = Math.atan2(dy, dx)
            let da = Math.abs(((adir - pdir) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2))
            if (da > Math.PI) da = Math.PI * 2 - da
            const feasible = da >= 0.45 && da <= Math.PI - 0.45
            if (feasible && (!bestAim || d2 < bestAim.d2)) bestAim = { d2, pt: tp[vi], tc, vi }
            if (!fallbackAim || d2 < fallbackAim.d2) fallbackAim = { d2, pt: tp[vi], tc, vi }
          }
        }
        if (!bestAim) bestAim = fallbackAim
        if (bestAim) {
          aimTarget = bestAim
        }
      }
      let res
      if (aimTarget) {
        const pts = constructiveFork(origin, aimTarget.pt, rng)
        // a real crack cannot cross an existing fracture: truncate the path at
        // the earliest crack it meets along the way (ignoring the parent it is
        // attached to right at its origin)
        let bestHit = null, bestCut = Infinity
        for (let ci = 0; ci < cracks.length; ci++) {
          const cp = cracks[ci].points
          for (let si = 0; si < cp.length - 1; si++) {
            for (let pi = 0; pi < pts.length - 1; pi++) {
              const hitPt = segX(pts[pi], pts[pi + 1], cp[si], cp[si + 1])
              if (!hitPt) continue
              const dStart = Math.hypot(hitPt[0] - origin[0], hitPt[1] - origin[1])
              if (dStart < 0.02) continue
              const along = pi + Math.hypot(hitPt[0] - pts[pi][0], hitPt[1] - pts[pi][1]) / (Math.hypot(pts[pi + 1][0] - pts[pi][0], pts[pi + 1][1] - pts[pi][1]) || 1)
              if (along < bestCut) {
                bestCut = along
                const ex = cp[si + 1][0] - cp[si][0], ey = cp[si + 1][1] - cp[si][1]
                const L2 = ex * ex + ey * ey
                const tt = L2 ? ((hitPt[0] - cp[si][0]) * ex + (hitPt[1] - cp[si][1]) * ey) / L2 : 0
                bestHit = { crack: ci, segIdx: si, t: tt, point: hitPt, seg: pi }
              }
            }
          }
        }
        if (bestHit) {
          const cut = pts.slice(0, bestHit.seg + 1)
          cut.push([bestHit.point[0], bestHit.point[1]])
          res = { points: cut, endType: 'termination', hit: bestHit }
        } else {
          res = { points: pts, endType: 'termination', hit: { crack: aimTarget.tc, segIdx: aimTarget.vi, t: 0, point: [aimTarget.pt[0], aimTarget.pt[1]], merged: true } }
        }
      } else {
        res = propagate(origin, fdir, rng, cracks, { crack: parentIdx, before: segI - 1 }, undefined, undefined, undefined, seekPt)
      }
      // record the fork split on the parent
      const fork = {
        points: res.points, kind: 'fork', parent: parentIdx,
        parentSeg: segI, parentT: segT, startType: 'fork',
        endType: res.endType, hit: res.hit,
      }
      cracks.push(fork)
    }
    resolveCrossings(cracks)
    const layout = buildArrangement(id, seed + salt * 0, imp, theta, rImpact, cracks, T)
    const problems = validate(layout, T, idx, P)
    if (!problems) { layout.salt = salt; return layout }
  }
  throw new Error('could not generate valid layout for id ' + id)
}

/* ---------------- planar arrangement / face extraction ---------------- */

function key(x, y) { return x.toFixed(9) + ',' + y.toFixed(9) }

// Build the planar graph: nodes (junctions, rim endpoints, rim arc corners)
// and edges (crack chains + rim arcs), then walk faces consistently.
function buildArrangement(id, seed, imp, theta, rImpact, cracks, T) {
  // 1. split parent polylines at fork origins and termination hits so every
  // junction is an exact shared point object reference in the chains.
  const chains = []
  // clone polylines; insert splits deepest-first to keep indices valid
  const splits = new Map() // crackIdx -> [{segIdx, point}]
  function addSplit(ci, segIdx, t, point) {
    if (!splits.has(ci)) splits.set(ci, [])
    splits.get(ci).push({ segIdx, t, point })
  }
  cracks.forEach((c, ci) => {
    if (c.kind === 'fork') addSplit(c.parent, c.parentSeg, c.parentT, c.points[0])
    if (c.endType === 'termination' && c.hit && !c.hit.merged) addSplit(c.hit.crack, c.hit.segIdx, c.hit.t, c.hit.point)
  })
  const work = cracks.map((c) => ({ c, pts: c.points.map((p) => [p[0], p[1]]) }))
  for (const [ci, list] of splits) {
    // sort splits by position along polyline descending, split once per segIdx+point
    const w = work[ci]
    const uniq = new Map()
    for (const s of list) uniq.set(s.segIdx + ':' + key(s.point[0], s.point[1]), s)
    const sorted = [...uniq.values()].sort((a, b) => (b.segIdx - a.segIdx) || (b.t - a.t))
    for (const s of sorted) {
      w.pts = splitAt(w.pts, s.segIdx, 0, s.point)
    }
  }

  // 2. node table: exact float coordinates shared by reference equality of
  // value via a canonical key map (rounded to 1e-9 — safe because junctions
  // are exact shared computations and rim/crack points are 0.04 apart).
  const nodeIndex = new Map()
  const nodes = []
  function nodeAt(p) {
    const k = key(p[0], p[1])
    if (!nodeIndex.has(k)) { nodeIndex.set(k, nodes.length); nodes.push([p[0], p[1]]) }
    return nodeIndex.get(k)
  }

  // edges as chains of node ids; keep the geometric points for seam output
  const edges = []
  function addChain(pts, kind, tag) {
    const ids = pts.map(nodeAt)
    // drop zero-length consecutive duplicates
    const cleanPts = [pts[0]], cleanIds = [ids[0]]
    for (let i = 1; i < pts.length; i++) {
      if (ids[i] === cleanIds[cleanIds.length - 1]) continue
      cleanPts.push(pts[i]); cleanIds.push(ids[i])
    }
    if (cleanIds.length < 2) return
    for (let i = 0; i < cleanIds.length - 1; i++) {
      edges.push({
        a: cleanIds[i], b: cleanIds[i + 1],
        pa: cleanPts[i], pb: cleanPts[i + 1],
        kind, tag,
      })
    }
  }

  work.forEach((w, ci) => addChain(w.pts, 'crack', ci))

  // 3. rim: collect rim nodes (endpoints of cracks with |p| ~ 1), sort by
  // angle, build arc chains subdivided at ~2 degrees.
  const rimNodes = []
  for (const e of edges) {
    for (const [nid, p] of [[e.a, e.pa], [e.b, e.pb]]) {
      const r = Math.hypot(p[0], p[1])
      if (r > 0.995 && !rimNodes.includes(nid)) rimNodes.push(nid)
    }
  }
  rimNodes.sort((u, v) => Math.atan2(nodes[u][1], nodes[u][0]) - Math.atan2(nodes[v][1], nodes[v][0]))
  const nR = rimNodes.length
  for (let i = 0; i < nR; i++) {
    const aN = rimNodes[i], bN = rimNodes[(i + 1) % nR]
    let a0 = Math.atan2(nodes[aN][1], nodes[aN][0])
    let a1 = Math.atan2(nodes[bN][1], nodes[bN][0])
    if (i === nR - 1) a1 += TAU
    if (a1 < a0) a1 += TAU
    const span = a1 - a0
    const div = Math.max(1, Math.ceil(span / (TAU / 180)))
    const pts = [nodes[aN].slice()]
    for (let d = 1; d < div; d++) {
      const aa = a0 + (span * d) / div
      pts.push([Math.cos(aa), Math.sin(aa)])
    }
    pts.push(nodes[bN].slice())
    addChain(pts, 'rim', i)
  }

  // 3b. contract micro edges (length < 1e-6): union their endpoints and drop
  // them — degenerate splits must not produce angle noise at walking time.
  const parent = nodes.map((_, i) => i)
  function find(x) { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x] } return x }
  function union(a2, b2) { const ra = find(a2), rb = find(b2); if (ra !== rb) parent[ra] = rb }
  const len2 = (e) => { const dx = e.pb[0] - e.pa[0], dy = e.pb[1] - e.pa[1]; return dx * dx + dy * dy }
  for (const e of edges) if (len2(e) < 0.007 * 0.007) union(e.a, e.b)
  if (edges.some((e) => find(e.a) !== e.a || find(e.b) !== e.b || find(e.a) === find(e.b))) {
    const remap = new Map()
    const nn = []
    for (let i = 0; i < nodes.length; i++) {
      const r = find(i)
      if (!remap.has(r)) { remap.set(r, nn.length); nn.push(nodes[r]) }
    }
    const ne = []
    for (const e of edges) {
      const a2 = remap.get(find(e.a)), b2 = remap.get(find(e.b))
      if (a2 === b2) continue
      ne.push({ a: a2, b: b2, pa: nn[a2], pb: nn[b2], kind: e.kind, tag: e.tag })
    }
    nodes.length = 0; nodes.push(...nn)
    edges.length = 0; edges.push(...ne)
  }

  // 4. half-edge face walking: successor of directed edge u->v is the edge at v
  // that is next-clockwise from the reverse direction (keeps face on left).
  const inc = nodes.map(() => [])
  function outAngle(ei, node) {
    const e = edges[ei]
    const q = nodes[e.a === node ? e.b : e.a]
    const p = nodes[node]
    return Math.atan2(q[1] - p[1], q[0] - p[0])
  }
  edges.forEach((e, ei) => {
    inc[e.a].push({ ei, ang: outAngle(ei, e.a) })
    inc[e.b].push({ ei, ang: outAngle(ei, e.b) })
  })
  const visited = new Set() // 'ei:f'/'ei:r'
  const pieces = []
  for (let ei0 = 0; ei0 < edges.length; ei0++) {
    for (const startFwd of [true, false]) {
      const key0 = ei0 + (startFwd ? ':f' : ':r')
      if (visited.has(key0)) continue
      let ei = ei0, fwd = startFwd
      const poly = []
      let closed = false
      for (let g = 0; g < 20000; g++) {
        const k = ei + (fwd ? ':f' : ':r')
        if (visited.has(k)) break
        visited.add(k)
        const e = edges[ei]
        const u = fwd ? e.a : e.b
        const v = fwd ? e.b : e.a
        poly.push([nodes[u][0], nodes[u][1]])
        const revAng = Math.atan2(nodes[u][1] - nodes[v][1], nodes[u][0] - nodes[v][0])
        const list = inc[v]
        let best = null, bestDelta = Infinity
        for (const cand of list) {
          if (cand.ei === ei && list.length > 1) continue
          let delta = ((revAng - cand.ang) % TAU + TAU) % TAU
          if (delta === 0) delta = TAU
          if (delta < bestDelta) { bestDelta = delta; best = cand }
        }
        if (!best) break
        ei = best.ei
        fwd = edges[ei].a === v
        if (ei === ei0 && fwd === startFwd) { closed = true; break }
      }
      if (closed && poly.length >= 3) pieces.push(poly)
    }
  }

  // 5. keep interior faces: positive-area faces inside the disk; the outer
  // face is negative-area. Also merge collinear duplicate walks (each face
  // is found once per boundary edge — dedupe by canonical vertex signature).
  const cleaned = []
  const seen = new Set()
  for (const poly of pieces) {
    const area = signedArea(poly)
    if (area <= 1e-9) continue // outer face or degenerate
    // canonical signature: sorted rounded vertices
    const sig = poly.map((p) => key(p[0], p[1])).sort().join('|')
    if (seen.has(sig)) continue
    seen.add(sig)
    cleaned.push({ points: poly, area })
  }

  return {
    id, seed, impact: { x: imp[0], y: imp[1], r: rImpact, theta },
    cracks: work.map((w, ci) => ({
      points: w.pts, kind: w.c.kind, parent: w.c.parent,
      startType: w.c.startType, endType: w.c.endType, hit: w.c.hit || null,
    })),
    pieces: cleaned.map((c) => c.points),
    seams: {
      nodes: nodes.map((n) => n.slice()),
      edges: edges.map((e) => ({ a: e.a, b: e.b, kind: e.kind, crack: e.tag })),
    },
    targets: T,
  }
}

function signedArea(poly) {
  let s = 0
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i], b = poly[(i + 1) % poly.length]
    s += a[0] * b[1] - b[0] * a[1]
  }
  return s / 2
}

/* ---------------- validation for regeneration ---------------- */

export const lastProblems = []
function segX(p1, p2, p3, p4) {
  const d1x = p2[0] - p1[0], d1y = p2[1] - p1[1], d2x = p4[0] - p3[0], d2y = p4[1] - p3[1]
  const den = d1x * d2y - d1y * d2x
  if (Math.abs(den) < 1e-15) return null
  const t = ((p3[0] - p1[0]) * d2y - (p3[1] - p1[1]) * d2x) / den
  const u = ((p3[0] - p1[0]) * d1y - (p3[1] - p1[1]) * d1x) / den
  if (t > 1e-9 && t < 1 - 1e-9 && u > 1e-9 && u < 1 - 1e-9) return [p1[0] + d1x * t, p1[1] + d1y * t]
  return null
}


// Exact post-hoc crossing resolution: scan each crack against all earlier cracks
// (and itself) and truncate at the first true crossing along its path. Origin
// neighbourhoods (the crack is physically attached there) are excluded. Exact
// registered junction points are not crossings.
function resolveCrossings(cracks) {
  for (let b = 1; b < cracks.length; b++) {
    const B = cracks[b].points
    const start = B[0]
    let bestAlong = Infinity, bestHit = null
    const consider = (a) => {
      const A = cracks[a].points
      for (let i = 0; i < B.length - 1; i++) {
        if (i > bestAlong) break
        for (let j = 0; j < A.length - 1; j++) {
          const hitPt = segX(B[i], B[i + 1], A[j], A[j + 1])
          if (!hitPt) continue
          // not a crossing if it is exactly the shared origin/junction point
          if (a === cracks[b].parent && Math.hypot(hitPt[0] - start[0], hitPt[1] - start[1]) < 0.02) continue
          // registered junction: hit point coincides with an exact vertex of both
          const segLen = Math.hypot(B[i + 1][0] - B[i][0], B[i + 1][1] - B[i][1]) || 1
          const along = i + Math.hypot(hitPt[0] - B[i][0], hitPt[1] - B[i][1]) / segLen
          if (along < bestAlong) {
            const ex = A[j + 1][0] - A[j][0], ey = A[j + 1][1] - A[j][1]
            const L2 = ex * ex + ey * ey
            const tt = L2 ? ((hitPt[0] - A[j][0]) * ex + (hitPt[1] - A[j][1]) * ey) / L2 : 0
            bestAlong = along
            bestHit = { crack: a, segIdx: j, t: tt, point: hitPt, seg: i }
          }
        }
      }
    }
    for (let a = 0; a < b; a++) consider(a)
    // self-crossing: scan own segments separated by 3+
    let selfAlong = Infinity, selfHit = null
    for (let i = 0; i < B.length - 1; i++) {
      if (i > selfAlong) break
      for (let j = i + 3; j < B.length - 1; j++) {
        const hitPt = segX(B[i], B[i + 1], B[j], B[j + 1])
        if (!hitPt) continue
        const segLen = Math.hypot(B[i + 1][0] - B[i][0], B[i + 1][1] - B[i][1]) || 1
        const along = i + Math.hypot(hitPt[0] - B[i][0], hitPt[1] - B[i][1]) / segLen
        if (along < selfAlong) { selfAlong = along; selfHit = { seg: i, point: hitPt } }
      }
    }
    let cut = null
    if (bestHit && (!selfHit || bestAlong <= selfAlong)) cut = bestHit
    else if (selfHit) cut = { seg: selfHit.seg, point: selfHit.point, self: true }
    if (cut) {
      cracks[b].points = B.slice(0, cut.seg + 1).concat([[cut.point[0], cut.point[1]]])
      cracks[b].endType = 'termination'
      cracks[b].hit = cut.self ? { crack: b, segIdx: cut.seg, t: 0.5, point: cut.point } : { crack: cut.crack, segIdx: cut.segIdx, t: cut.t, point: cut.point }
    }
  }
}

function hasUnregisteredCrossings(cracks) {
  for (let a = 0; a < cracks.length; a++) {
    const A = cracks[a].points
    // self-crossings (separated by 3+ segments)
    for (let i = 0; i < A.length - 1; i++) for (let j = i + 3; j < A.length - 1; j++) {
      if (segX(A[i], A[i + 1], A[j], A[j + 1])) return true
    }
    for (let b = a + 1; b < cracks.length; b++) {
      const B = cracks[b].points
      for (let i = 0; i < A.length - 1; i++) for (let j = 0; j < B.length - 1; j++) {
        const hit = segX(A[i], A[i + 1], B[j], B[j + 1])
        if (!hit) continue
        // registered junctions share an exact point on both polylines
        let reg = false
        for (const q of A) { if (Math.hypot(q[0] - hit[0], q[1] - hit[1]) < 1e-9) { reg = true; break } }
        if (!reg) for (const q of B) { if (Math.hypot(q[0] - hit[0], q[1] - hit[1]) < 1e-9) { reg = true; break } }
        if (!reg) {
          if (cracks.length < 20) lastXDetail.push('c' + a + cracks[a].kind[0] + 'p' + cracks[a].parent + ' x c' + b + cracks[b].kind[0] + 'p' + cracks[b].parent + ' @seg' + i + '/' + (A.length-1) + ',' + j + '/' + (B.length-1))
          return true
        }
      }
    }
  }
  return false
}
export const lastXDetail = []

function validate(layout, T, idx, P) {
  const JSPACE = (P && P.jspace) || 0.055
  const pieces = layout.pieces
  function bad(m) { lastProblems.push(m); if (lastProblems.length > 40) lastProblems.shift(); return m }
  if (hasUnregisteredCrossings(layout.cracks)) return bad('unregistered crossing')
  // --- Q-2648 bounded-shard constraints ---
  // junction spacing: junctions (fork origins, terminations) on one crack must be
  // at least ~0.09 apart in arc length — closer spacing makes thin fragments
  {
    const junctions = new Map() // crackIdx -> [arc positions]
    const arcPos = (crack, segIdx, t) => {
      let acc = 0
      const p = crack.points
      for (let i = 0; i < segIdx && i < p.length - 1; i++) acc += Math.hypot(p[i + 1][0] - p[i][0], p[i + 1][1] - p[i][1])
      if (segIdx < p.length - 1) acc += Math.hypot(p[segIdx + 1][0] - p[segIdx][0], p[segIdx + 1][1] - p[segIdx][1]) * t
      return acc
    }
    const addJ = (ci, pos) => { if (!junctions.has(ci)) junctions.set(ci, []); junctions.get(ci).push(pos) }
    for (const c of layout.cracks) {
      if (c.kind === 'fork' && c.parent >= 0) {
        // origin arc position on parent: locate nearest segment endpoint projection
        const parent = layout.cracks[c.parent]
        const o = c.points[0]
        let bestD = Infinity, bestPos = 0
        let acc = 0
        for (let i = 0; i < parent.points.length - 1; i++) {
          const a = parent.points[i], b = parent.points[i + 1]
          const ex = b[0] - a[0], ey = b[1] - a[1]
          const L2 = ex * ex + ey * ey
          const segLen = Math.sqrt(L2)
          if (L2) {
            let t = ((o[0] - a[0]) * ex + (o[1] - a[1]) * ey) / L2
            t = t < 0 ? 0 : t > 1 ? 1 : t
            const d = Math.hypot(o[0] - (a[0] + ex * t), o[1] - (a[1] + ey * t))
            if (d < bestD) { bestD = d; bestPos = acc + segLen * t }
          }
          acc += segLen
        }
        addJ(c.parent, bestPos)
        // fork departure angle vs parent direction at origin
        if (c.points.length >= 2) {
          const fd = Math.atan2(c.points[1][1] - o[1], c.points[1][0] - o[0])
          // parent direction at the origin segment
          let acc2 = 0, pdir = 0
          for (let i = 0; i < parent.points.length - 1; i++) {
            const a = parent.points[i], b = parent.points[i + 1]
            const segLen = Math.hypot(b[0] - a[0], b[1] - a[1])
            if (acc2 + segLen >= bestPos) { pdir = Math.atan2(b[1] - a[1], b[0] - a[0]); break }
            acc2 += segLen
          }
          let da = Math.abs(((fd - pdir) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2))
          if (da > Math.PI) da = Math.PI * 2 - da
          if (da < 0.21 || da > Math.PI - 0.21) return bad('needle fork angle')
        }
      }
      if (c.endType === 'termination' && c.hit) {
        addJ(c.hit.crack, arcPos(layout.cracks[c.hit.crack], c.hit.segIdx, c.hit.t || 0))
        // termination meeting angle vs target direction
        if (c.points.length >= 2) {
          const n = c.points.length
          const td = Math.atan2(c.points[n - 1][1] - c.points[n - 2][1], c.points[n - 1][0] - c.points[n - 2][0])
          const target = layout.cracks[c.hit.crack]
          const si = Math.min(c.hit.segIdx, target.points.length - 2)
          const ta = target.points[si], tb = target.points[si + 1]
          const tdir = Math.atan2(tb[1] - ta[1], tb[0] - ta[0])
          let da = Math.abs(((td - tdir) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2))
          if (da > Math.PI) da = Math.PI * 2 - da
          if (da < 0.21 || da > Math.PI - 0.21) return bad('grazing termination angle')
        }
      }
    }
    for (const [, list] of junctions) {
      list.sort((x, y) => x - y)
      for (let i = 1; i < list.length; i++) {
        if (list[i] - list[i - 1] < JSPACE) return bad('junction spacing')
      }
    }
  }
  // bounded minimum hydraulic width per piece: no slivers below meshable scale
  {
    for (const poly of pieces) {
      const a = Math.abs(signedArea(poly))
      const per = perimeter(poly)
      if ((2 * a) / per < 0.018) return bad('thin sliver')
    }
    // bounded corner sharpness: no interior corner sharper than ~12 degrees
    for (const poly of pieces) {
      for (let i = 0; i < poly.length; i++) {
        const p = poly[i], q = poly[(i + 1) % poly.length], o = poly[(i - 1 + poly.length) % poly.length]
        const v1 = [o[0] - p[0], o[1] - p[1]], v2 = [q[0] - p[0], q[1] - p[1]]
        const l1 = Math.hypot(...v1), l2 = Math.hypot(...v2)
        if (l1 < 1e-9 || l2 < 1e-9) continue
        const cosA = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
        const ang = Math.acos(Math.max(-1, Math.min(1, cosA)))
        const cross = v1[0] * v2[1] - v1[1] * v2[0]
        if (cross < 0 && ang < 0.21) return bad('needle corner')
      }
    }
  }
  if (pieces.length < 3) return bad('too few pieces')
  const areas = pieces.map(signedArea)
  const tot = areas.reduce((a, b) => a + b, 0)
  if (Math.abs(tot - Math.PI) > 0.02) return bad('coverage off: ') + tot.toFixed(4)
  const ratio = Math.max(...areas) / Math.min(...areas)
  if (ratio < 3) return bad('piece ratio too even: ') + ratio.toFixed(2)
  // at least one true termination at another crack
  if (!layout.cracks.some((c) => c.endType === 'termination' && c.hit && c.hit.crack !== c.parent)) return bad('no termination')
  // at least one true fork (by construction, but verify structurally)
  if (!layout.cracks.some((c) => c.kind === 'fork')) return bad('no fork')
  if (layout.cracks.length !== T.total) return bad('wrong crack count')
  if (layout.cracks.filter((c) => c.kind === 'fork').length !== T.forks) return bad('wrong fork count')
  // a few long cracks: at least two reaching rim with length >= 0.7
  const longRim = layout.cracks.filter((c) => c.endType === 'rim' && chainLen(c.points) >= 0.7).length
  if (longRim < 2) return bad('too few long cracks')
  // no round central piece
  for (const poly of pieces) {
    const a = signedArea(poly)
    const cen = centroid(poly)
    const cr = Math.hypot(cen[0], cen[1])
    if (cr < 0.2) {
      const per = perimeter(poly)
      const circ = 4 * Math.PI * a / (per * per)
      if (circ > 0.9) return bad('round central piece')
    }
  }
  // no degenerate micro-slivers (numeric artifacts of grazing junctions)
  if (Math.min(...areas) < 0.0005 * Math.PI) return bad('micro sliver piece')
  // small-piece progression floor
  const small = areas.filter((a) => a < 0.04 * Math.PI).length
  if (small < T.minSmall) return bad('too few small pieces')
  return null
}

function chainLen(pts) {
  let L = 0
  for (let i = 0; i < pts.length - 1; i++) L += Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
  return L
}
function perimeter(poly) { return chainLen(poly.concat([poly[0]])) }
function centroid(poly) {
  let x = 0, y = 0
  for (const p of poly) { x += p[0]; y += p[1] }
  return [x / poly.length, y / poly.length]
}


// Q-2650: repinned per-id seed offsets from the documented seed scan
// (seed-search.mjs, offsets 0-40, objective: max min-width, then max corner, then min ratio).
// Effective deterministic seed = (1000 + id*131 + REPIN_OFFSETS[id] * 7919) >>> 0.
const REPIN_OFFSETS = { 2: 31, 6: 9, 8: 31, 12: 20, 14: 24, 17: 0, 20: 14, 24: 21, 25: 11, 26: 22, 31: 7, 34: 17 }
const BASE_SEEDS = {}
BREAK_IDS.forEach((bid) => { BASE_SEEDS[bid] = (1000 + bid * 131 + (REPIN_OFFSETS[bid] || 0) * 7919) >>> 0 })

// Q-2654: optional parameter overrides for the controlled comparison.
// Defaults reproduce the exact Q-2650 byte-identical geometry for all ids.
export const DEFAULT_PARAMS = { rBase: 0.42, rSpread: 0.33, rIdx: 0.02, fan: 1.7, jspace: 0.055 }
// Q-2654: per-id parameter pins from the controlled grid comparison (param-search.mjs).
// Only high-complexity ids where a strictly better feasible combo was measured are
// pinned; all other ids keep exact Q-2650 byte-identical default-parameter geometry.
export const PARAM_PINS = {
  14: { rBase: 0.3, rSpread: 0.3, rIdx: 0.02, fan: 1.2, jspace: 0.04 },
  24: { rBase: 0.55, rSpread: 0.3, rIdx: 0.02, fan: 1.2, jspace: 0.08 },
  26: { rBase: 0.42, rSpread: 0.33, rIdx: 0.02, fan: 1.2, jspace: 0.04 },
}
export function breakLayout(id, seed, params) {
  const n = typeof id === 'string' ? parseInt(id, 10) : id
  const idx = BREAK_IDS.indexOf(n)
  if (idx < 0) throw new Error('unknown break id ' + id)
  const s = (seed === undefined ? BASE_SEEDS[n] : seed | 0) >>> 0
  const layout = generate(n, idx, s, params === undefined ? PARAM_PINS[n] : params)
  layout.stats = computeStats(layout)
  return layout
}

export function computeStats(layout) {
  const areas = layout.pieces.map(signedArea)
  const crackCount = layout.cracks.length
  const forkCount = layout.cracks.filter((c) => c.kind === 'fork').length
  const termCount = layout.cracks.filter((c) => c.endType === 'termination').length
  const rimCount = layout.cracks.filter((c) => c.endType === 'rim').length
  return {
    pieceCount: layout.pieces.length,
    crackCount, forkCount, terminationCount: termCount, rimCount,
    areas,
    largestRatio: Math.max(...areas) / Math.min(...areas),
    smallPieces: areas.filter((a) => a < 0.04 * Math.PI).length,
    coverage: areas.reduce((a, b) => a + b, 0),
  }
}

export { signedArea, centroid, perimeter, chainLen, generate, levelTargets, buildArrangement, validate }
export default breakLayout
