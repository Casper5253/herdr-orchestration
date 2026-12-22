import assert from 'node:assert/strict'
import motion from './src/motion.js'

const raw = new Uint32Array(100 * 100)
const samples = [
  [10, 10, 0x00000000, 'transparent'],
  [11, 10, 0x40112233, 'partial-low'],
  [12, 10, 0x01020304, 'partial-one'],
  [13, 10, 0xfe123456, 'partial-high'],
  [14, 10, 0xffabcdef, 'opaque'],
]
for (const [x, y, color] of samples) raw[y * 100 + x] = color
const r = {id: 'alpha-roundtrip', base: 11, count: 4, anchor: [50, 50], mask: 'default'}
const art = motion.prepare(r, raw)
assert.equal(art.cells.length, 4)
for (const [x, y, color, label] of samples.slice(1)) {
  const cell = art.cells.find(([cx, cy]) => cx === x && cy === y)
  assert(cell, label + ' cell missing')
  assert.equal(cell[2], color, label + ' prepare RGBA changed')
}
const out = new Uint32Array(220 * 156)
const n = motion.renderPet(r, art, {x: 0, y: 0, open: 1000, dx: 0, dy: 0, t: 0}, out, 220, 156, 110, 132)
assert.equal(n, 4)
const left = 110 - 50, top = 132 - r.base
for (const [x, y, color, label] of samples.slice(1)) {
  assert.equal(out[(top + y) * 220 + left + x], color, label + ' render RGBA changed')
}
assert.equal(out[top * 220 + left + 10], 0, 'alpha 0 rendered')
console.log('alpha 0/partial/255 exact RGBA round-trip pass:', samples.length - 1, 'nonzero pixels')
