// compact 12x4 comparison sheet: rows = ids, cols = module generations
import * as m2629 from '../Q-2628/breaks.mjs'
import * as m2648 from '../Q-2648/shards-alt.mjs'
import * as m2650 from '../Q-2650/shards-refined.mjs'
import * as m2654 from '../Q-2654/shards-param.mjs'
import { writeFileSync } from 'node:fs'
const MODULES = [['q2629', m2629], ['q2648', m2648], ['q2650', m2650], ['q2654', m2654]]
const CELL = 108, PAD = 6, LABEL = 11
const COLS = 4, ROWS = 12
const W = COLS * (CELL + PAD) + PAD + 30, H = ROWS * (CELL + PAD + LABEL) + PAD + LABEL
let svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" style="background:#1c1c20;font-family:monospace">\n`
MODULES.forEach(([name], c) => {
  svg += `<text x="${PAD + c * (CELL + PAD) + 30}" y="${LABEL}" fill="#ccc" font-size="10">${name}</text>\n`
})
function tile(L, ox, oy) {
  const cx = ox + CELL / 2, cy = oy + CELL / 2, r = CELL / 2 - 4
  const X = (x) => cx + x * r, Y = (y) => cy - y * r
  let s = `<g><circle cx="${cx}" cy="${cy}" r="${r}" fill="#efe6cc" stroke="#555" stroke-width="0.5"/>\n`
  L.pieces.forEach((poly, pi) => {
    const pts = poly.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    s += `<polygon points="${pts}" fill="${pi % 2 ? '#e6dcc0' : '#efe6cc'}" stroke="none"/>\n`
  })
  for (const c of L.cracks) {
    const pts = c.points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    s += `<polyline points="${pts}" fill="none" stroke="#3a2f28" stroke-width="0.9"/>\n`
  }
  return s + '</g>\n'
}
m2629.BREAK_IDS.forEach((id, row) => {
  const oy = PAD + LABEL + row * (CELL + PAD + LABEL)
  svg += `<text x="2" y="${oy + CELL / 2}" fill="#bbb" font-size="9">id${String(id).padStart(2, '0')}</text>\n`
  MODULES.forEach(([name, mod], c) => {
    const ox = PAD + 26 + c * (CELL + PAD)
    svg += tile(mod.breakLayout(id), ox, oy)
  })
})
svg += '</svg>\n'
writeFileSync('comparison-sheet.svg', svg)
console.log('sheet written')
