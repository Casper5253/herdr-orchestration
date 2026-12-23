// Hue audit helper: classify each pixel to nearest of the pattern's palette
// colors, dominant hue = salience (coverage x saturation) weighted winner.
import { samplePattern } from './patterns.mjs'

export function rgb2hsl(r, g, b) {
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
function hexrgb(h) {
  return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)]
}
// palette per pattern [role, hex]
export const PALETTES = {
  2:  [['base', '#fff9e7'], ['pigment', '#254888']],
  6:  [['base', '#add5ce'], ['pigment', '#393a39']],
  8:  [['base', '#f9f7f0'], ['pigment', '#2b3c70']],
  12: [['base', '#b16a4d'], ['pigment', '#bd302a']],
  14: [['base', '#244581'], ['pigment', '#fff9e2']],
  17: [['base', '#52302b'], ['pigment', '#dfa936']],
  20: [['base', '#f2e7d8'], ['pigment', '#cc7162']],
  24: [['base', '#667145'], ['pigment', '#bf7540']],
  25: [['baseA', '#99baaa'], ['baseB', '#eddfbf'], ['pigment', '#bc4b32']],
  26: [['base', '#182c46'], ['pigment', '#eeb23d']],
  31: [['base', '#4d6a67'], ['pigment', '#f8f6df']],
  34: [['base', '#f4eccf'], ['pigment', '#39857c']],
}
export function auditSeeded(id, seed, N = 64) {
  const pal = PALETTES[id].map(([role, hex]) => {
    const rgb = hexrgb2(hex)
    const mx = Math.max(...rgb) / 255, mn = Math.min(...rgb) / 255
    return { role, hex, rgb, hsvSat: mx ? (mx - mn) / mx : 0, hue: rgb2hsl(...rgb)[0], cov: 0 }
  })
  let n = 0
  for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) {
    const x = (i / (N - 1)) * 2.04 - 1.02
    const z = (j / (N - 1)) * 2.04 - 1.02
    const c = samplePattern(id, x, z, { seed })
    let best = 1e18, bk = 0
    pal.forEach((p, k) => {
      const d = (c[0] - p.rgb[0]) ** 2 + (c[1] - p.rgb[1]) ** 2 + (c[2] - p.rgb[2]) ** 2
      if (d < best) { best = d; bk = k }
    })
    pal[bk].cov++; n++
  }
  let winner = null, bestSal = -1
  for (const p of pal) {
    const sal = (p.cov / n) * p.hsvSat
    if (sal > bestSal) { bestSal = sal; winner = p }
  }
  return winner.hue
}
function hexrgb2(h) {
  return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)]
}
export function audit(id, N = 96, palettes = PALETTES) {
  const pal = palettes[id].map(([role, hex]) => {
    const rgb = hexrgb(hex)
    const mx = Math.max(...rgb) / 255, mn = Math.min(...rgb) / 255
    const hsvSat = mx ? (mx - mn) / mx : 0
    return { role, hex, rgb, hsl: rgb2hsl(...rgb), hsvSat, cov: 0 }
  })
  let n = 0
  for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) {
    const x = (i / (N - 1)) * 2.04 - 1.02
    const z = (j / (N - 1)) * 2.04 - 1.02
    const c = samplePattern(id, x, z)
    let best = 1e18, bk = 0
    pal.forEach((p, k) => {
      const d = (c[0] - p.rgb[0]) ** 2 + (c[1] - p.rgb[1]) ** 2 + (c[2] - p.rgb[2]) ** 2
      if (d < best) { best = d; bk = k }
    })
    pal[bk].cov++; n++
  }
  let winner = null, bestSal = -1
  for (const p of pal) {
    const share = p.cov / n
    const sal = share * p.hsvSat
    p.share = share; p.sal = sal
    if (sal > bestSal) { bestSal = sal; winner = p }
  }
  return { dom: winner.hsl[0], winner: winner.role, pal }
}
if (process.argv[1] && process.argv[1].endsWith('hue-audit.mjs')) {
  const order = [2, 6, 8, 12, 14, 17, 20, 24, 25, 26, 31, 34]
  const res = {}
  for (const id of order) {
    const a = audit(id)
    res[id] = a.dom
    const detail = a.pal.map(p => `${p.role}:${p.hex} cov${(p.share * 100).toFixed(0)}% sal${p.sal.toFixed(3)} hue${p.hsl[0].toFixed(0)}`).join(' ')
    console.log(`${String(id).padStart(2, '0')} dom=${a.dom.toFixed(1)} (${a.winner})  ${detail}`)
  }
  for (let k = 0; k + 1 < order.length; k++) {
    let d = Math.abs(res[order[k]] - res[order[k + 1]]) % 360
    if (d > 180) d = 360 - d
    console.log(`${order[k]}<->${order[k + 1]}: ${d.toFixed(1)} deg ${d >= 30 ? 'OK' : 'FAIL'}`)
  }
}
