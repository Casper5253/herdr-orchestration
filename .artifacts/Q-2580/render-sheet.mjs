// Offline contact-sheet renderer: pure Node, no dependencies.
// Renders each pattern tile to a PPM (P6) sheet plus per-pattern PPMs.
import { samplePattern, PATTERN_IDS } from './patterns.mjs'
import { writeFileSync } from 'node:fs'

function renderTile(id, size) {
  const buf = new Float64Array(size * size * 3)
  for (let j = 0; j < size; j++) {
    for (let i = 0; i < size; i++) {
      // upper-left texture orientation: row 0 = top = lowest z
      const x = (i / (size - 1)) * 2.04 - 1.02
      const z = (j / (size - 1)) * 2.04 - 1.02
      const [r, g, b] = samplePattern(id, x, z)
      const o = (j * size + i) * 3
      buf[o] = r; buf[o + 1] = g; buf[o + 2] = b
    }
  }
  return buf
}

function ppm(width, height, pix) {
  const head = Buffer.from(`P6\n${width} ${height}\n255\n`)
  const body = Buffer.alloc(width * height * 3)
  for (let i = 0; i < width * height * 3; i++) body[i] = Math.max(0, Math.min(255, Math.round(pix[i])))
  return Buffer.concat([head, body])
}

export function buildSheet(ids, tile = 96, gap = 6, cols = 4) {
  const rows = Math.ceil(ids.length / cols)
  const W = cols * tile + (cols + 1) * gap
  const H = rows * tile + (rows + 1) * gap
  const pix = new Float64Array(W * H * 3).fill(24)
  ids.forEach((id, k) => {
    const t = renderTile(id, tile)
    const cx = gap + (k % cols) * (tile + gap)
    const cy = gap + Math.floor(k / cols) * (tile + gap)
    for (let j = 0; j < tile; j++) for (let i = 0; i < tile; i++) {
      for (let c = 0; c < 3; c++) {
        pix[((cy + j) * W + cx + i) * 3 + c] = t[(j * tile + i) * 3 + c]
      }
    }
  })
  return ppm(W, H, pix)
}

if (process.argv[1] && process.argv[1].endsWith('render-sheet.mjs')) {
  const ids = process.argv.slice(2).map(Number)
  const use = ids.length ? ids : PATTERN_IDS
  writeFileSync('contact-sheet.ppm', buildSheet(use))
  for (const id of use) {
    writeFileSync(`pattern-${String(id).padStart(2, '0')}.ppm`, ppm(256, 256, renderTile(id, 256)))
  }
  console.log('rendered', use.join(','))
}
