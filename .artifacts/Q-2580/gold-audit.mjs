// Gold-camouflage audit for 17/26 palette variants.
// Representative gold swatch: #c9a227 (documented offline proxy for kintsugi
// repair gold — NOT a simulation of real seam metal, lighting or geometry).
import { samplePattern } from './patterns.mjs'

export const GOLD = '#c9a227'
function hexrgb(h) { return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)] }
function hsl(r, g, b) {
  r /= 255; g /= 255; b /= 255
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2
  if (mx === mn) return [0, 0, l]
  const d = mx - mn
  const s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn)
  let hh
  if (mx === r) hh = ((g - b) / d + (g < b ? 6 : 0)) / 6
  else if (mx === g) hh = ((b - r) / d + 2) / 6
  else hh = ((r - g) / d + 4) / 6
  return [hh * 360, s, l]
}
function hsvSat(r, g, b) {
  const mx = Math.max(r, g, b) / 255, mn = Math.min(r, g, b) / 255
  return mx ? (mx - mn) / mx : 0
}
function lum(rgb) {
  const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }
  return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])
}
function circ(a, b) {
  let d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

export function goldMetrics(pigHex, baseHex) {
  const g = hexrgb(GOLD), p = hexrgb(pigHex), b = hexrgb(baseHex)
  const gh = hsl(...g)[0], ph = hsl(...p)[0], bh = hsl(...b)[0]
  return {
    goldHue: +gh.toFixed(1),
    pigHueDist: +circ(ph, gh).toFixed(1),
    baseHueDist: +circ(bh, gh).toFixed(1),
    pigSatDelta: +(hsvSat(...g) - hsvSat(...p)).toFixed(2),
    lumGoldOnPig: +((Math.max(lum(g), lum(p)) + 0.05) / (Math.min(lum(g), lum(p)) + 0.05)).toFixed(2),
    lumGoldOnBase: +((Math.max(lum(g), lum(b)) + 0.05) / (Math.min(lum(g), lum(b)) + 0.05)).toFixed(2),
  }
}

// dominant hue of a variant using same salience method as hue-audit
export function variantDominant(id, palette, baseHex, pigHex, N = 64) {
  const cols = [[baseHex, 'base'], [pigHex, 'pig']].map(([hex, role]) => {
    const rgb = hexrgb(hex)
    return { hex, role, rgb, sat: hsvSat(...rgb), hue: hsl(...rgb)[0], cov: 0 }
  })
  let n = 0
  for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) {
    const x = (i / (N - 1)) * 2.04 - 1.02, z = (j / (N - 1)) * 2.04 - 1.02
    const c = samplePattern(id, x, z, palette ? { palette } : {})
    let best = 1e18, bk = 0
    cols.forEach((p, k) => {
      const d = (c[0] - p.rgb[0]) ** 2 + (c[1] - p.rgb[1]) ** 2 + (c[2] - p.rgb[2]) ** 2
      if (d < best) { best = d; bk = k }
    })
    cols[bk].cov++; n++
  }
  let winner = cols[0], ws = -1
  for (const p of cols) {
    const sal = (p.cov / n) * p.sat
    if (sal > ws) { ws = sal; winner = p }
  }
  return { dom: winner.hue, winner: winner.role, pigCov: cols[1].cov / n }
}

if (process.argv[1] && process.argv[1].endsWith('gold-audit.mjs')) {
  const variants = {
    '17-default': [17, null, '#52302b', '#dfa936'],
    '17-a ivory/plum': [17, 'a', '#3f2436', '#e6d9c0'],
    '17-b verdigris': [17, 'b', '#3e2c25', '#3da58c'],
    '26-default': [26, null, '#182c46', '#eeb23d'],
    '26-a silver': [26, 'a', '#182c46', '#c3ccd6'],
    '26-b celadon': [26, 'b', '#182c46', '#a9c4bb'],
  }
  const nb = { 14: 218.7, 20: 8.5, 25: 150.9, 31: 173.8 }
  for (const [name, [id, pal, baseH, pigH]] of Object.entries(variants)) {
    const gm = goldMetrics(pigH, baseH)
    const vd = variantDominant(id, pal, baseH, pigH)
    let sepInfo = ''
    if (id === 17) {
      const s14 = circ(vd.dom, nb[14]).toFixed(1), s20 = circ(vd.dom, nb[20]).toFixed(1)
      sepInfo = `sep14=${s14} sep20=${s20}`
    } else {
      const s25 = circ(vd.dom, nb[25]).toFixed(1), s31 = circ(vd.dom, nb[31]).toFixed(1)
      sepInfo = `sep25=${s25} sep31=${s31}`
    }
    console.log(`${name}: dom=${vd.dom.toFixed(1)}(${vd.winner}) pigCov=${(vd.pigCov * 100).toFixed(1)}% | goldHueDist pig=${gm.pigHueDist} base=${gm.baseHueDist} satDelta=${gm.pigSatDelta} lum gold/pig=${gm.lumGoldOnPig} gold/base=${gm.lumGoldOnBase} | ${sepInfo}`)
  }
}
