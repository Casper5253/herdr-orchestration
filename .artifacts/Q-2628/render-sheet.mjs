// Offline SVG contact sheet: all twelve break layouts rendered from pure geometry.
import { breakLayout, BREAK_IDS, signedArea } from './breaks.mjs'
import { writeFileSync } from 'node:fs'

const CELL = 260, COLS = 4, PAD = 14
const rows = Math.ceil(BREAK_IDS.length / COLS)
const W = COLS * (CELL + PAD) + PAD, H = rows * (CELL + PAD + 18) + PAD
let svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" style="background:#1c1c20;font-family:monospace">\n`
BREAK_IDS.forEach((id, i) => {
  const L = breakLayout(id)
  const col = i % COLS, row = Math.floor(i / COLS)
  const ox = PAD + col * (CELL + PAD), oy = PAD + row * (CELL + PAD + 18)
  const cx = ox + CELL / 2, cy = oy + CELL / 2, r = CELL / 2 - 8
  const X = (x) => cx + x * r, Y = (y) => cy - y * r
  svg += `<g><circle cx="${cx}" cy="${cy}" r="${r}" fill="#efe6cc" stroke="#555" stroke-width="1.5"/>\n`
  // pieces: fill each with a subtle alternating shade so fragmentation reads
  L.pieces.forEach((poly, pi) => {
    const pts = poly.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    const shade = pi % 2 ? '#e6dcc0' : '#efe6cc'
    svg += `<polygon points="${pts}" fill="${shade}" stroke="none"/>\n`
  })
  // cracks as seam lines on top
  for (const c of L.cracks) {
    const pts = c.points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')
    svg += `<polyline points="${pts}" fill="none" stroke="#3a2f28" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>\n`
  }
  const im = L.impact
  svg += `<circle cx="${X(im.x)}" cy="${Y(im.y)}" r="3.5" fill="#a33"/>\n`
  const areas = L.pieces.map(signedArea)
  svg += `<text x="${ox + 4}" y="${oy + CELL + 14}" fill="#bbb" font-size="11">id${String(id).padStart(2, '0')} pieces ${L.pieces.length} cracks ${L.cracks.length} ratio ${(Math.max(...areas) / Math.min(...areas)).toFixed(0)}x</text></g>\n`
})
svg += '</svg>\n'
writeFileSync('contact-sheet.svg', svg)
console.log('contact-sheet.svg written', W + 'x' + H)
