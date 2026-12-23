// Compact contact sheet: bounded-shard alternative (top row per pair vs original bottom)
import { breakLayout, BREAK_IDS } from './shards-alt.mjs'
import { breakLayout as origLayout } from '../Q-2628/breaks.mjs'
import { writeFileSync } from 'node:fs'

const CELL = 150, COLS = 6, PAD = 10
const rowsTotal = Math.ceil(BREAK_IDS.length / COLS) * 2
const W = COLS * (CELL + PAD) + PAD, H = rowsTotal * (CELL + PAD + 13) + PAD
let svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" style="background:#1c1c20;font-family:monospace">\n`
function tile(L, ox, oy, label) {
  const cx = ox + CELL / 2, cy = oy + CELL / 2, r = CELL / 2 - 5
  const X = (x) => cx + x * r, Y = (y) => cy - y * r
  let s = `<g><circle cx="${cx}" cy="${cy}" r="${r}" fill="#efe6cc" stroke="#555"/>\n`
  L.pieces.forEach((poly, pi) => {
    const pts = poly.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    s += `<polygon points="${pts}" fill="${pi % 2 ? '#e6dcc0' : '#efe6cc'}" stroke="none"/>\n`
  })
  for (const c of L.cracks) {
    const pts = c.points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    s += `<polyline points="${pts}" fill="none" stroke="#3a2f28" stroke-width="1.2"/>\n`
  }
  s += `<circle cx="${X(L.impact.x)}" cy="${Y(L.impact.y)}" r="2.5" fill="#a33"/>\n`
  s += `<text x="${ox + 2}" y="${oy + CELL + 11}" fill="#bbb" font-size="9">${label}</text></g>\n`
  return s
}
BREAK_IDS.forEach((id, i) => {
  const col = i % COLS, row = Math.floor(i / COLS)
  const ox = PAD + col * (CELL + PAD)
  const oyA = PAD + row * 2 * (CELL + PAD + 13)
  svg += tile(breakLayout(id), ox, oyA, `id${String(id).padStart(2, '0')} ALT`)
  svg += tile(origLayout(id), ox, oyA + CELL + PAD + 13, `id${String(id).padStart(2, '0')} orig`)
})
svg += '</svg>\n'
writeFileSync('contact-sheet.svg', svg)
console.log('sheet written', W + 'x' + H)
