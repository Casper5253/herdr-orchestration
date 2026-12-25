// Q-2580 Kintsugi glaze patterns — twelve procedural motifs.
// Pure math, no dependencies, no Three.js/document access.
//
// samplePattern(id, x, z, options) -> [r, g, b] in 0..255 (sRGB bytes).
//   x, z: normalized planar glaze coordinates in [-1.02, 1.02],
//         upper-left texture orientation as in honeyGlaze: z increases
//         downward in texture space (v = .35 + z * 2.32 on the 1024 canvas).
//   id:   piece number, numeric or zero-padded string (2, '02', ...).
//   options.seed (default 0): integer domain offset for deterministic variation.
//
// samplePatternCyl(id, azimuth, height, options) — optional cylindrical sampler
// for tall vessels: azimuth normalized 0..1 around the vessel, height 0..1
// bottom-to-top. Thin unwrap onto the same planar motifs; no fake surface
// detail, no curvature correction (documented limitation).
//
// Every pattern is a pure function of its inputs: fully deterministic.

const TAU = Math.PI * 2

function hexrgb(h) {
  return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)]
}
function clamp(v, a, b) { return v < a ? a : v > b ? b : v }
function smoothstep(a, b, v) {
  const t = clamp((v - a) / (b - a), 0, 1)
  return t * t * (3 - 2 * t)
}
function mixc(a, b, t) {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}

// Precomputed palette constants — hoisted out of per-pixel calls.
// Values are identical to the hexrgb calls they replace (pure refactor).
const COL = {}
for (const h of ['fff9e7','254888','add5ce','393a39','f9f7f0','2b3c70','b16a4d','bd302a',
  '244581','fff9e2','52302b','dfa936','f2e7d8','cc7162','667145','bf7540','99baaa','eddfbf',
  'bc4b32','182c46','eeb23d','4d6a67','f8f6df','f4eccf','39857c','3f2436','e6d9c0','3e2c25',
  '3da58c','c3ccd6','a9c4bb','3f5f8a','8a3f6b']) COL[h] = hexrgb('#' + h)

// Deterministic integer-lattice hash -> [0,1)
function ih(ix, iz, seed) {
  let n = (Math.imul(ix, 374761393) + Math.imul(iz, 668265263) + Math.imul(seed | 0, 974634211)) >>> 0
  n = Math.imul(n ^ (n >>> 13), 1274126177) >>> 0
  return ((n ^ (n >>> 16)) >>> 0) / 4294967296
}
// Smooth value noise
function vnoise(x, z, seed) {
  const ix = Math.floor(x), iz = Math.floor(z)
  const fx = x - ix, fz = z - iz
  const ux = fx * fx * fx * (fx * (fx * 6 - 15) + 10)
  const uz = fz * fz * fz * (fz * (fz * 6 - 15) + 10)
  const a = ih(ix, iz, seed), b = ih(ix + 1, iz, seed)
  const c = ih(ix, iz + 1, seed), d = ih(ix + 1, iz + 1, seed)
  return a + (b - a) * ux + (c - a) * uz + (a - b - c + d) * ux * uz
}
function fbm(x, z, seed, oct = 3) {
  let v = 0, amp = 0.5, f = 1
  for (let i = 0; i < oct; i++) {
    v += amp * vnoise(x * f, z * f, seed + i * 101)
    amp *= 0.5; f *= 2.03
  }
  return v
}

// Subtle ceramic grain, shared by all glazes (±small luminance/pigment wobble).
function applyGrain(rgb, x, z, seed, tap = 1) {
  const g = (fbm(x * 9 + 40, z * 9 + 40, seed + 7, 3) - 0.5) * 9 * tap
  const g2 = (fbm(x * 23 + 90, z * 23 + 90, seed + 31, 2) - 0.5) * 4 * tap
  return [
    clamp(Math.round(rgb[0] + g + g2), 0, 255),
    clamp(Math.round(rgb[1] + g + g2 * 0.6), 0, 255),
    clamp(Math.round(rgb[2] + g - g2 * 0.4), 0, 255),
  ]
}

// Soft pigment edge blend: inside SDF distance d<0 is pigment.
function glaze(base, pigment, d, edge) {
  const t = smoothstep(edge, -edge, d)
  return mixc(base, pigment, t)
}

/* ---------------- 02 Blue stripe: cobalt stripes on chalk ---------------- */
function p02(x, z, seed, C) {
  const nx = C ? C.nx : x
  const fr = C && C.fr ? C.fr : 2.3
  const base = COL.fff9e7, pig = COL['254888']
  // Bold hand-painted vertical stripes with slight wobble and width variation.
  const tap = C ? C.t : 1
  const wob = (fbm(z * 1.6, x * 0.4, seed + 11, 2) - 0.5) * 0.22 * tap
  const sx = (x + wob) * fr
  const f = sx - Math.floor(sx)
  // stripe occupies center ~58% of each period, edges softly rounded
  const d = Math.abs(f - 0.5) - 0.24
  let rgb = glaze(base, pig, d, 0.035)
  // faint brush-tone variation inside the stripes
  const tone = (fbm(x * 5 + 7, z * 5, seed + 12, 2) - 0.5) * tap + 0.5
  if (d < 0) rgb = mixc(rgb, mixc(pig, base, 0.12), clamp((tone - 0.5) * 0.9, 0, 0.5))
  return rgb
}

/* ---------------- 06 Pebble dish: charcoal stones on duck egg ---------------- */
function p06(x, z, seed, C) {
  const cell = C && C.cell ? C.cell : 0.52
  const ncx = C && C.ncx ? C.ncx : 0
  const base = COL.add5ce, pig = COL['393a39']
  // Jittered grid of rounded organic stones.
  const gx = x / cell, gz = z / cell
  const ix = Math.floor(gx), iz = Math.floor(gz)
  let best = 1e9
  for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
    const cx = ix + dx, cz = iz + dz
    const cwx = ncx ? ((cx % ncx) + ncx) % ncx : cx
    const jx = (ih(cwx, cz, seed + 21) - 0.5) * 0.5
    const jz = (ih(cwx, cz, seed + 22) - 0.5) * 0.5
    const px = (cx + 0.5 + jx) * cell, pz = (cz + 0.5 + jz) * cell
    const r = cell * (0.33 + ih(cwx, cz, seed + 23) * 0.12)
    // organic wobble of the stone outline
    const dxp = x - px, dzp = z - pz
    const dist = Math.hypot(dxp, dzp)
    // exact early reject: wob never drops below -0.0175, so this stone cannot
    // improve best; skipping is bit-exact (FP addition is monotonic)
    if (dist - r - 0.0175 > best) continue
    const ang = Math.atan2(dzp, dxp)
    const wob = (vnoise(Math.cos(ang) * 1.2 + cwx * 7, Math.sin(ang) * 1.2 + cz * 7, seed + 24) - 0.5) * 0.035
    const d = dist - r + wob
    if (d < best) best = d
  }
  return glaze(base, pig, best, 0.02)
}

/* ---------------- 08 Rice bowl: indigo grains on porcelain ---------------- */
function p08(x, z, seed, C) {
  const cell = C && C.cell ? C.cell : 0.30
  const ncx = C && C.ncx ? C.ncx : 0
  const base = COL.f9f7f0, pig = COL['2b3c70']
  // Scattered elongated rice-grain dashes at varied angles.
  const gx = x / cell, gz = z / cell
  const ix = Math.floor(gx), iz = Math.floor(gz)
  let best = 1e9
  for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
    const cx = ix + dx, cz = iz + dz
    const cwx = ncx ? ((cx % ncx) + ncx) % ncx : cx
    const jx = (ih(cwx, cz, seed + 31) - 0.5) * 0.45
    const jz = (ih(cwx, cz, seed + 32) - 0.5) * 0.45
    const px = (cx + 0.5 + jx) * cell, pz = (cz + 0.5 + jz) * cell
    const ang = ih(cwx, cz, seed + 33) * TAU
    const ca = Math.cos(ang), sa = Math.sin(ang)
    const lx = (x - px) * ca + (z - pz) * sa
    const lz = -(x - px) * sa + (z - pz) * ca
    // grain: elongated rounded oval ~0.19 x 0.052
    const ex = lx / 0.095, ez = lz / 0.026
    const d = (Math.hypot(ex, ez) - 1) * 0.026
    if (d < best) best = d
  }
  return glaze(base, pig, best, 0.012)
}

/* ---------------- 12 Poppy pot: scarlet petals on terracotta ---------------- */
function flowerMask(x, z, cx, cz, R, petals, rot, seed) {
  const dx = x - cx, dz = z - cz
  const r = Math.hypot(dx, dz)
  const th = Math.atan2(dz, dx) + rot
  // petal outline: lobed radius, petals overlap like poppy cups
  const lob = 0.86 + 0.14 * Math.cos(petals * th)
  const wob = (fbm(Math.cos(th) * 2 + cx * 5, Math.sin(th) * 2 + cz * 5, seed, 2) - 0.5) * 0.12
  return r - R * lob * (1 + wob)
}
function p12(x, z, seed, C) {
  const base = COL.b16a4d, pig = COL.bd302a
  const dark = mixc(pig, [40, 10, 8], 0.45)
  let rgb = base
  // one large poppy upper-left of center, one smaller lower-right
  const d1 = flowerMask(x, z, -0.28, -0.30, 0.52, 5, 0.4, seed + 41)
  const d2 = flowerMask(x, z, 0.38, 0.42, 0.40, 5, 1.2, seed + 42)
  const d3 = flowerMask(x, z, 0.55, -0.58, 0.28, 5, 2.1, seed + 43)
  rgb = glaze(rgb, pig, d1, 0.02)
  rgb = glaze(rgb, pig, d2, 0.02)
  rgb = glaze(rgb, pig, d3, 0.02)
  // dark seed centers
  const c1 = Math.hypot(x + 0.28, z + 0.30) - 0.075
  const c2 = Math.hypot(x - 0.38, z - 0.42) - 0.055
  rgb = glaze(rgb, dark, c1, 0.015)
  rgb = glaze(rgb, dark, c2, 0.015)
  return rgb
}

/* ---------------- 14 River plate: white foam on deep blue ---------------- */
function p14(x, z, seed, C) {
  const nx = C ? C.nx : x
  const kw = C && C.kw ? C.kw : 3.1
  const base = COL['244581'], pig = COL.fff9e2
  // Sinuous horizontal flow bands with foam speckle along crests.
  let rgb = base
  const tap = C ? C.t : 1
  const flow = z + 0.16 * Math.sin(x * kw + fbm(x * 2, z * 2, seed + 51, 2) * 4.0 * tap)
  const band = flow * 4.2
  const f = band - Math.floor(band)
  // thin crest line per band
  const dLine = Math.abs(f - 0.5) - 0.075
  rgb = glaze(rgb, pig, dLine / 4.2, 0.016)
  // foam speckle clustered near the crest lines
  const sp = (fbm(x * 14 + 3, z * 14, seed + 52, 3) - 0.5) * tap + 0.5
  const nearCrest = smoothstep(0.24, 0.05, Math.abs(f - 0.5))
  if (nearCrest > 0 && sp > 0.62 - nearCrest * 0.18) {
    rgb = mixc(rgb, pig, clamp((sp - 0.55) * 2.2, 0, 0.85))
  }
  return rgb
}

/* ---------------- 17 Star bowl: ochre stars on black tea brown ---------------- */
function starMask(lx, lz, R, points, rot) {
  const r = Math.hypot(lx, lz)
  const th = Math.atan2(lz, lx) + rot
  // triangular angular profile: linear radius between sharp tips and valleys
  const seg = TAU / points
  let u = ((th % seg) + seg) % seg / seg        // 0..1 within one point sector
  const tri = u < 0.5 ? u * 2 : 2 - u * 2        // 0 at valley, 1 at tip
  const spik = 0.40 + 0.60 * tri
  return r - R * spik
}
// 17 palette variants (opt-in, gold-camouflage alternatives; default unchanged):
//   a: plum-night ivory — aubergine-brown ground, matte ivory stars
//   b: verdigris — greyed dark tea ground, verdigris teal stars
const P17 = {
  a: { base: '#3f2436', pig: '#e6d9c0' },
  b: { base: '#3e2c25', pig: '#3da58c' },
}
function p17(x, z, seed, C, palette) {
  const cell = C && C.cell ? C.cell : 0.29
  const ncx = C && C.ncx ? C.ncx : 0
  const pal = palette && P17[palette] ? P17[palette] : null
  const base = pal ? COL[pal.base.slice(1)] : COL['52302b'], pig = pal ? COL[pal.pig.slice(1)] : COL.dfa936
  const gx = x / cell, gz = z / cell
  const ix = Math.floor(gx), iz = Math.floor(gz)
  let best = 1e9
  for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
    const cx = ix + dx, cz = iz + dz
    const cwx = ncx ? ((cx % ncx) + ncx) % ncx : cx
    const jx = (ih(cwx, cz, seed + 61) - 0.5) * 0.20
    const jz = (ih(cwx, cz, seed + 62) - 0.5) * 0.20
    const px = (cx + 0.5 + jx) * cell, pz = (cz + 0.5 + jz) * cell
    const R = 0.115 + ih(cwx, cz, seed + 63) * 0.06
    const rot = ih(cwx, cz, seed + 64) * TAU
    const lx = x - px, lz = z - pz
    // exact early reject: spik <= 1 means d >= dist - R (FP-monotonic), so a
    // star this far out can never improve best — skip its trig bit-exactly
    if (Math.hypot(lx, lz) - R > best) continue
    const d = starMask(lx, lz, R, 5, rot)
    if (d < best) best = d
  }
  return glaze(base, pig, best, 0.014)
}

/* ---------------- 20 Shell dish: coral ribs on pearl ---------------- */
function p20(x, z, seed, C) {
  const nx = C ? C.nx : x
  const base = COL.f2e7d8, pig = COL.cc7162
  // Scallop fan: ribs radiating from a low focus, plus faint growth arcs.
  const fx = 0, fz = 1.05
  const dx = x - fx, dz = z - fz
  const r = Math.hypot(dx, dz)
  const ang = Math.atan2(dz, dx)
  let rgb = base
  if (r > 0.12) {
    const ribN = 9
    const a = ang / Math.PI * ribN
    const fr = a - Math.floor(a)
    // cyl: rib phase is mirror-complementary across the seam, so any wobble must
    // vanish at the seam band — taper it with cos(x*pi/2.04) (zero at |x|=1.02)
    const wob = C
      ? Math.cos(x * Math.PI / 2.04) * (fbm(x * 3, z * 3, seed + 71, 2) - 0.5) * 0.14
      : (fbm(r * 3, ang * 3, seed + 71, 2) - 0.5) * 0.14
    const d = (Math.abs(fr - 0.5 + wob) - 0.13) * (r * Math.PI / ribN)
    rgb = glaze(rgb, pig, d, 0.018)
  }
  // faint concentric growth arcs, lighter pigment
  const arc = r * 5.2
  const fa = arc - Math.floor(arc)
  const da = (Math.abs(fa - 0.5) - 0.06) * 0.09
  rgb = glaze(rgb, mixc(pig, base, 0.72), da, 0.025)
  return rgb
}

/* ---------------- 24 Leaf bowl: copper veins on moss ---------------- */
function leafVeins(x, z, cx, cz, len, rot, seed) {
  // leaf-local coords along midrib
  const ca = Math.cos(rot), sa = Math.sin(rot)
  const lx = (x - cx) * ca + (z - cz) * sa
  const lz = -(x - cx) * sa + (z - cz) * ca
  // leaf body extent: tapered oval along lx in [-len, len]
  let d = 1e9
  // midrib
  if (lx > -len && lx < len) d = Math.min(d, Math.abs(lz) - 0.016)
  // lateral veins branching toward the tip at +-40deg, spaced along midrib
  const n = 5
  for (let i = 0; i < n; i++) {
    const t0 = -len * 0.72 + (i / (n - 1)) * len * 1.35
    if (lx >= t0 && lx <= t0 + len * 0.62) {
      const prog = (lx - t0) / (len * 0.62)
      const spread = prog * len * 0.42 * (1 - prog * 0.55)
      const taper = 1 - Math.abs(prog - 0.4) * 0.6
      const wseg = 0.013 * taper
      d = Math.min(d, Math.abs(Math.abs(lz) - spread) - wseg)
    }
  }
  return d
}
const P24 = {
  a: { pig: '#3f5f8a' },
}
function p24(x, z, seed, C, palette) {
  const pal = palette && P24[palette] ? P24[palette] : null
  const base = COL['667145'], pig = pal ? COL[pal.pig.slice(1)] : COL.bf7540
  let rgb = base
  const d1 = leafVeins(x, z, -0.28, -0.15, 0.62, -0.5, seed + 81)
  const d2 = leafVeins(x, z, 0.42, 0.45, 0.45, 2.3, seed + 82)
  rgb = glaze(rgb, pig, d1, 0.012)
  rgb = glaze(rgb, pig, d2, 0.012)
  return rgb
}

/* ---------------- 25 Tall vase: vermilion reeds on celadon/cream ---------------- */
function p25(x, z, seed, C) {
  const nx = C ? C.nx : x
  const celadon = COL['99baaa'], cream = COL.eddfbf, pig = COL.bc4b32
  // two-tone ground: celadon upper, cream lower, soft horizontal transition
  const tap = C ? C.t : 1
  const tt = smoothstep(0.28, 0.52, z + (fbm(x * 3, z * 3, seed + 91, 2) - 0.5) * 0.1 * tap)
  let rgb = mixc(celadon, cream, tt)
  // vertical reeds with gentle sway, a few leaf blades
  const xs = [-0.62, -0.34, -0.05, 0.26, 0.58]
  let best = 1e9
  for (let i = 0; i < xs.length; i++) {
    const sway = (fbm(z * 1.4 + i * 3, i * 7.3, seed + 92, 2) - 0.5) * 0.16
    const rx = xs[i] + sway + z * z * 0.06 * (i % 2 ? 1 : -1)
    const h = ih(i, 0, seed + 93)
    const top = -1.02 + h * 0.55
    if (z > top) {
      best = Math.min(best, Math.abs(x - rx) - 0.013)
      // long thin leaf blades arching off the stem
      const bz = -0.25 - h * 0.45
      if (z > bz - 0.02 && z < bz + 0.62) {
        const t = (z - bz) / 0.62
        const dir = i % 2 ? 1 : -1
        // blade arcs outward and droops: fast initial divergence then vertical fall
        const blx = rx + dir * (Math.sin(Math.min(t * 1.4, 1.2)) * 0.22)
        best = Math.min(best, Math.abs(x - blx) - 0.011 * (1 - t) - 0.002)
      }
    }
  }
  return glaze(rgb, pig, best, 0.012)
}

/* ---------------- 26 Lantern jar: golden fish on midnight blue ---------------- */
function fishMask(x, z, cx, cz, len, rot) {
  const ca = Math.cos(rot), sa = Math.sin(rot)
  const lx = (x - cx) * ca + (z - cz) * sa
  const lz = -(x - cx) * sa + (z - cz) * ca
  // body: vesica/ellipse along lx in [-len/2, len/2]
  const ex = lx / (len * 0.5), ez = lz / (len * 0.21)
  const body = (Math.hypot(ex, ez) - 1) * len * 0.2
  // tail: triangle fan behind body
  let tail = 1e9
  if (lx < -len * 0.35 && lx > -len * 0.85) {
    const t = (-lx - len * 0.35) / (len * 0.5)
    tail = Math.abs(lz) - len * 0.30 * t - len * 0.02
  }
  return Math.min(body, tail)
}
// 26 palette variants (opt-in):
//   a: silver — silver-grey fish on midnight
//   b: celadon — pale celadon-jade fish on midnight
const P26 = {
  a: { pig: '#c3ccd6' },
  b: { pig: '#a9c4bb' },
}
function p26(x, z, seed, C, palette) {
  const pal = palette && P26[palette] ? P26[palette] : null
  const base = COL['182c46'], pig = pal ? COL[pal.pig.slice(1)] : COL.eeb23d
  let rgb = base
  const d1 = fishMask(x, z, -0.30, -0.34, 0.56, 0.25)
  const d2 = fishMask(x, z, 0.28, 0.30, 0.48, Math.PI - 0.35)
  const d3 = fishMask(x, z, 0.05, 0.72, 0.36, 0.1)
  rgb = glaze(rgb, pig, d1, 0.016)
  rgb = glaze(rgb, pig, d2, 0.016)
  rgb = glaze(rgb, pig, d3, 0.016)
  return rgb
}

/* ---------------- 31 Heron stand: white heron on slate ---------------- */
function capsule(x, z, ax, az, bx, bz, r) {
  const dx = bx - ax, dz = bz - az
  const L2 = dx * dx + dz * dz
  let t = L2 ? ((x - ax) * dx + (z - az) * dz) / L2 : 0
  t = clamp(t, 0, 1)
  return Math.hypot(x - (ax + dx * t), z - (az + dz * t)) - r
}
function p31(x, z, seed, C) {
  const base = COL['4d6a67'], pig = COL.f8f6df
  // one large standing heron in profile, facing right.
  // slate hue adjusted cooler-green for neighbour separation (see REPORT).
  let d = 1e9
  // body
  const bx = -0.05, bz = 0.28
  const ex = (x - bx) / 0.34, ez = (z - bz) / 0.17
  d = Math.min(d, (Math.hypot(ex, ez) - 1) * 0.2)
  // neck: S-curve of capsules rising from body front
  d = Math.min(d, capsule(x, z, 0.10, 0.16, 0.22, -0.16, 0.034))
  d = Math.min(d, capsule(x, z, 0.22, -0.16, 0.15, -0.50, 0.031))
  // head
  d = Math.min(d, Math.hypot(x - 0.17, z + 0.55) - 0.058)
  // beak
  d = Math.min(d, capsule(x, z, 0.20, -0.56, 0.52, -0.56, 0.012))
  // legs
  d = Math.min(d, capsule(x, z, -0.02, 0.44, -0.02, 0.86, 0.016))
  d = Math.min(d, capsule(x, z, 0.10, 0.44, 0.12, 0.86, 0.016))
  // tail sweep
  d = Math.min(d, capsule(x, z, -0.28, 0.22, -0.52, 0.02, 0.038))
  return glaze(base, pig, d, 0.014)
}

/* ---------------- 34 Incense jar: jade lattice on cream ---------------- */
const P34 = {
  a: { pig: '#8a3f6b' },
}
function p34(x, z, seed, C, palette) {
  const nx = C ? C.nx : x
  const pal = palette && P34[palette] ? P34[palette] : null
  const base = COL.f4eccf, pig = pal ? COL[pal.pig.slice(1)] : COL['39857c']
  // diagonal crosshatch lattice with soft hand-drawn wobble
  const sp = C && C.sp ? C.sp : 0.30
  const tap = C ? C.t : 1
  const wob1 = (fbm(x * 2.5, z * 2.5, seed + 101, 2) - 0.5) * 0.05 * tap
  const wob2 = (fbm(x * 2.5 + 9, z * 2.5 + 9, seed + 102, 2) - 0.5) * 0.05 * tap
  const u1 = ((x + z) / Math.SQRT2 + wob1) / sp
  const u2 = ((x - z) / Math.SQRT2 + wob2) / sp
  const f1 = u1 - Math.floor(u1), f2 = u2 - Math.floor(u2)
  const w = 0.10
  const d1 = (Math.abs(f1 - 0.5) - (0.5 - w)) * sp * -1
  const d2 = (Math.abs(f2 - 0.5) - (0.5 - w)) * sp * -1
  // line where near lattice line center
  const l1 = Math.abs(f1 - 0.5) * sp - w * sp * 0.5
  const l2 = Math.abs(f2 - 0.5) * sp - w * sp * 0.5
  const d = Math.min(l1, l2)
  return glaze(base, pig, d, 0.014)
}

/* ---------------- dispatch ---------------- */
const TABLE = {
  2: p02, 6: p06, 8: p08, 12: p12, 14: p14, 17: p17,
  20: p20, 24: p24, 25: p25, 26: p26, 31: p31, 34: p34,
}
export const PATTERN_IDS = Object.keys(TABLE).map(Number)

export function samplePattern(id, x, z, options = {}) {
  const n = typeof id === 'string' ? parseInt(id, 10) : id
  const fn = TABLE[n]
  if (!fn) throw new Error('unknown pattern id ' + id)
  const seed = (options.seed | 0) + n * 1000
  // options.palette: opt-in variant for gold-camouflage alternatives (17/26 only);
  // omitting it reproduces the approved default samples bit-exactly.
  return applyGrain(fn(x, z, seed, undefined, options.palette), x, z, seed)
}

// Cylindrical sampler for tall vessels: azimuth 0..1 around (wraps cleanly),
// height 0..1 bottom-to-top. Continuous periodic seam treatment: structural
// frequencies/cells are integer-fitted around the circumference and all
// position-based noise evaluates on a folded coordinate that matches exactly
// at both seam edges, so the wrap join is continuous. Placed motifs sit away
// from the seam. Still a planar unwrap — no curvature correction, no fake
// surface detail. Documented in REPORT.md.
function cylContext(n, t) {
  switch (n) {
    case 2: return { t, fr: 5 / 2.04 }
    case 6: return { t, cell: 2.04 / 4, ncx: 4 }
    case 8: return { t, cell: 2.04 / 7, ncx: 7 }
    case 14: return { t, kw: TAU / 2.04 }
    case 17: return { t, cell: 2.04 / 7, ncx: 7 }
    case 34: return { t, sp: 2.04 / (5 * Math.SQRT2) }
    default: return { t }
  }
}
export function samplePatternCyl(id, azimuth, height, options = {}) {
  const n = typeof id === 'string' ? parseInt(id, 10) : id
  const fn = TABLE[n]
  if (!fn) throw new Error('unknown pattern id ' + id)
  const seed = (options.seed | 0) + n * 1000
  const a = ((azimuth % 1) + 1) % 1
  const x = a * 2.04 - 1.02
  const z = (1 - clamp(height, 0, 1)) * 2.04 - 1.02
  // noise amplitudes taper to zero toward the seam (back of the vessel), so
  // the wrap join is continuous with no mirror artifacts; structural parts of
  // every motif are integer-fitted or placed away from the seam.
  const t = smoothstep(1.02, 0.72, Math.abs(x))
  const rgb = fn(x, z, seed, cylContext(n, t), options.palette)
  return applyGrain(rgb, x, z, seed, t)
}

export default samplePattern
