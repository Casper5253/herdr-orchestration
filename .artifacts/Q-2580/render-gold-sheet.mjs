// Gold-line contrast comparison sheet: original + variants for 17 and 26.
// A thin wavy illustrative gold line (#c9a227) traverses each swatch across
// both background and pigment regions. OFFLINE CONTRAST PROXY ONLY — no
// simulation of real seam metal, lighting or geometry.
import { samplePattern } from './patterns.mjs'
import { writeFileSync } from 'node:fs'
import { GOLD } from './gold-audit.mjs'

function hexrgb(h) { return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)] }
const G = hexrgb(GOLD)

function ppm(width, height, pix) {
  const head = Buffer.from(`P6\n${width} ${height}\n255\n`)
  const body = Buffer.alloc(width * height * 3)
  for (let i = 0; i < width * height * 3; i++) body[i] = Math.max(0, Math.min(255, Math.round(pix[i])))
  return Buffer.concat([head, body])
}

// swatch of one variant with a thin wavy gold seam proxy drawn over it
function swatch(id, palette, size) {
  const pix = new Float64Array(size * size * 3)
  for (let j = 0; j < size; j++) for (let i = 0; i < size; i++) {
    const x = (i / (size - 1)) * 2.04 - 1.02
    const z = (j / (size - 1)) * 2.04 - 1.02
    const c = samplePattern(id, x, z, palette ? { palette } : {})
    const o = (j * size + i) * 3
    pix[o] = c[0]; pix[o + 1] = c[1]; pix[o + 2] = c[2]
  }
  // gold line: diagonal wavy traverse, width ~1px, drawn over everything
  for (let i = 0; i < size; i++) {
    const t = i / size
    const jc = Math.round(size * (0.15 + 0.7 * t) + Math.sin(t * 9) * size * 0.05)
    for (const dj of [0]) {
      const j = jc + dj
      if (j >= 0 && j < size) {
        const o = (j * size + i) * 3
        pix[o] = G[0]; pix[o + 1] = G[1]; pix[o + 2] = G[2]
      }
    }
  }
  return pix
}

const rows = [
  ['17-orig', 17, null], ['17-A', 17, 'a'], ['17-B', 17, 'b'],
  ['26-orig', 26, null], ['26-A', 26, 'a'], ['26-B', 26, 'b'],
]
function buildGrid(size, fname) {
  const gap = 6, cols = 3
  const tileW = size, tileH = size
  const W = cols * tileW + (cols + 1) * gap
  const H = 2 * tileH + 3 * gap
  const pix = new Float64Array(W * H * 3).fill(20)
  rows.forEach(([label, id, pal], k) => {
    const t = swatch(id, pal, size)
    const col = k % 3, row = Math.floor(k / 3)
    const cx = gap + col * (tileW + gap), cy = gap + row * (tileH + gap)
    for (let j = 0; j < tileH; j++) for (let i = 0; i < tileW; i++) for (let c = 0; c < 3; c++)
      pix[((cy + j) * W + cx + i) * 3 + c] = t[(j * tileW + i) * 3 + c]
  })
  writeFileSync(fname, ppm(W, H, pix))
}
buildGrid(256, 'gold-compare-256.ppm')
buildGrid(64, 'gold-compare-64.ppm')
console.log('gold comparison sheets rendered')
