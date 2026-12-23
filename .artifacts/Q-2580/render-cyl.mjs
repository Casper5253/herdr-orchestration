// Unwrapped cylindrical sheets: azimuth horizontal, height vertical.
// Plus seam-centered close-ups (azimuth 0.9..1.1, join at image center).
import { samplePatternCyl, PATTERN_IDS } from './patterns.mjs'
import { writeFileSync } from 'node:fs'

function ppm(width, height, pix) {
  const head = Buffer.from(`P6\n${width} ${height}\n255\n`)
  const body = Buffer.alloc(width * height * 3)
  for (let i = 0; i < width * height * 3; i++) body[i] = Math.max(0, Math.min(255, Math.round(pix[i])))
  return Buffer.concat([head, body])
}
function renderCyl(id, W, H, a0, a1) {
  const pix = new Float64Array(W * H * 3)
  for (let j = 0; j < H; j++) for (let i = 0; i < W; i++) {
    const az = a0 + (i / (W - 1)) * (a1 - a0)
    const hgt = 1 - j / (H - 1)   // top row = top of vessel
    const [r, g, b] = samplePatternCyl(id, az, hgt)
    const o = (j * W + i) * 3
    pix[o] = r; pix[o + 1] = g; pix[o + 2] = b
  }
  return pix
}
const ids = PATTERN_IDS
// full unwrap sheets in a grid: each tile 128x96
{
  const tileW = 128, tileH = 96, gap = 6, cols = 4
  const rows = Math.ceil(ids.length / cols)
  const W = cols * tileW + (cols + 1) * gap, H = rows * tileH + (rows + 1) * gap
  const pix = new Float64Array(W * H * 3).fill(24)
  ids.forEach((id, k) => {
    const t = renderCyl(id, tileW, tileH, 0, 1)
    const cx = gap + (k % cols) * (tileW + gap), cy = gap + Math.floor(k / cols) * (tileH + gap)
    for (let j = 0; j < tileH; j++) for (let i = 0; i < tileW; i++) for (let c = 0; c < 3; c++)
      pix[((cy + j) * W + cx + i) * 3 + c] = t[(j * tileW + i) * 3 + c]
  })
  writeFileSync('cyl-unwrap.ppm', ppm(W, H, pix))
}
// seam close-ups: azimuth 0.85..1.15, join exactly at center column
{
  const tileW = 128, tileH = 96, gap = 6, cols = 4
  const rows = Math.ceil(ids.length / cols)
  const W = cols * tileW + (cols + 1) * gap, H = rows * tileH + (rows + 1) * gap
  const pix = new Float64Array(W * H * 3).fill(24)
  ids.forEach((id, k) => {
    const t = renderCyl(id, tileW, tileH, 0.85, 1.15)
    const cx = gap + (k % cols) * (tileW + gap), cy = gap + Math.floor(k / cols) * (tileH + gap)
    for (let j = 0; j < tileH; j++) for (let i = 0; i < tileW; i++) for (let c = 0; c < 3; c++)
      pix[((cy + j) * W + cx + i) * 3 + c] = t[(j * tileW + i) * 3 + c]
    // mark seam center column thin dark line removed — no overlay, keep pure
  })
  writeFileSync('cyl-join-closeup.ppm', ppm(W, H, pix))
}
console.log('cyl sheets rendered')
