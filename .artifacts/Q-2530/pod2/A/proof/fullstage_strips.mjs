import {readFileSync as read, writeFileSync as write, mkdirSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {inflateSync, deflateSync} from 'node:zlib'
import {fileURLToPath} from 'node:url'
import {dirname, resolve} from 'node:path'
import motion from '../../../../Q-2529/src/motion.js'
import {createStageRuntime, makeCanvas, renderFrame} from './stage_runtime.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const batch = resolve(here, '..')
const q2530 = resolve(batch, '../..')
const manifestPath = resolve(q2530, 'EXPECTED-POD2.json')
const manifest = JSON.parse(read(manifestPath, 'utf8'))
const artRoot = 'C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/'
const families = ['speck', 'moocalf', 'mistling', 'axlet']
const sha = data => createHash('sha256').update(data).digest('hex')
const crcTable = Array.from({length: 256}, (_, n) => {
  let c = n
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
function crc32(buf) {
  let c = 0xffffffff
  for (const b of buf) c = crcTable[(c ^ b) & 255] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function chunk(type, data) {
  const t = Buffer.from(type, 'ascii')
  const len = Buffer.alloc(4); len.writeUInt32BE(data.length)
  const body = Buffer.concat([t, data])
  const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body))
  return Buffer.concat([len, body, crc])
}
function encodePng(width, height, rgba) {
  const sig = Buffer.from([137,80,78,71,13,10,26,10])
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0); ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8; ihdr[9] = 6; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0
  const rows = Buffer.alloc((width * 4 + 1) * height)
  for (let y = 0; y < height; y++) {
    rows[y * (width * 4 + 1)] = 0
    rgba.copy(rows, y * (width * 4 + 1) + 1, y * width * 4, (y + 1) * width * 4)
  }
  return Buffer.concat([sig, chunk('IHDR', ihdr), chunk('IDAT', deflateSync(rows)), chunk('IEND', Buffer.alloc(0))])
}
function rgba(name) {
  const data = read(name), w = data.readUInt32BE(16), h = data.readUInt32BE(20)
  const channels = {2: 3, 6: 4}[data[25]]
  if (!channels || data[24] !== 8 || data[28]) throw Error('PNG format ' + name)
  const idat = []
  for (let i = 8; i < data.length;) {
    const n = data.readUInt32BE(i)
    if (data.toString('ascii', i + 4, i + 8) === 'IDAT') idat.push(data.subarray(i + 8, i + 8 + n))
    i += n + 12
  }
  const raw = inflateSync(Buffer.concat(idat)), stride = w * channels, out = Buffer.alloc(stride * h)
  let p = 0
  for (let y = 0; y < h; y++) {
    const mode = raw[p++]
    for (let i = y * stride; i < (y + 1) * stride; i++) {
      const a = i % stride >= channels ? out[i - channels] : 0
      const b = y ? out[i - stride] : 0
      const c = y && i % stride >= channels ? out[i - stride - channels] : 0
      const pa = Math.abs(b - c), pb = Math.abs(a - c), pc = Math.abs(a + b - 2 * c)
      const f = mode === 0 ? 0 : mode === 1 ? a : mode === 2 ? b : mode === 3 ? (a + b) >> 1 : pa <= pb && pa <= pc ? a : pb <= pc ? b : c
      out[i] = raw[p++] + f
    }
  }
  return {out, w, h, channels}
}
function diffPixels(a, b) {
  let n = 0
  for (let i = 0; i < a.length; i += 4) {
    if (a[i] !== b[i] || a[i + 1] !== b[i + 1] || a[i + 2] !== b[i + 2] || a[i + 3] !== b[i + 3]) n++
  }
  return n
}

const stripWidth = 220, stripHeight = 156
mkdirSync(resolve(here, 'fullstage-strips'), {recursive: true})
const api = createStageRuntime()
const canvas = makeCanvas(stripWidth, stripHeight)
const index = {frames_per_strip: 7, tile: [stripWidth, stripHeight], note: 'Offline full-stage strips rendered through the exact Q-2529 stage/effect code in a deterministic fake canvas; browser proof remains separate.', families: {}, records: []}
let total = 0
for (const family of families) {
  const file = resolve(batch, family + '.json')
  const data = JSON.parse(read(file, 'utf8'))
  const expected = manifest[family]
  const dir = resolve(here, 'fullstage-strips', family)
  mkdirSync(dir, {recursive: true})
  index.families[family] = []
  const ids = data.recipes.map(r => r.id)
  if (JSON.stringify(ids) !== JSON.stringify(expected.map(r => r.id))) throw Error('ids ' + family)
  if (new Set(data.recipes.map(r => JSON.stringify(r.path))).size !== 17) throw Error('duplicate paths ' + family)
  for (const r of data.recipes) {
    const manifestRow = expected.find(row => row.id === r.id)
    const filePath = artRoot + manifestRow.sprite.slice('art/creatures/'.length)
    const png = read(filePath)
    if (sha(png) !== r.sha256) throw Error('source hash ' + r.id)
    const {out, w, h, channels} = rgba(filePath)
    if (w !== 100 || h !== 100 || channels !== 4) throw Error('size ' + r.id)
    const raw = new Uint32Array(out.buffer, out.byteOffset, 10000)
    for (let i = 0; i < raw.length; i++) if (!(raw[i] >>> 24)) raw[i] = 0
    const art = motion.prepare(r, raw)
    const leadCells = art.cells.filter(c => c[3]).length
    const leadRatio = leadCells / art.cells.length
    if (!r.part || leadCells < 30) throw Error('missing lead part ' + r.id)
    if (leadRatio > .65) throw Error('oversize lead part ' + r.id + ' ' + leadRatio)
    const leadOffsets = new Set(), bodyPositions = new Set()
    let maxLeadTravel = 0
    for (let t = 0; t <= r.contact; t += 5) {
      const p = motion.sample(r, t)
      leadOffsets.add(p.dx + ',' + p.dy)
      bodyPositions.add(p.x + ',' + p.y + ',' + p.open)
      maxLeadTravel = Math.max(maxLeadTravel, Math.abs(p.dx) + Math.abs(p.dy))
    }
    const final = motion.sample(r, r.duration)
    if (final.x || final.y || final.dx || final.dy || final.open !== 100) throw Error('final pose not settled ' + r.id)
    if (leadOffsets.size < 5 || maxLeadTravel < 7) throw Error('lead trait not independently moving ' + r.id)
    if (bodyPositions.size < 5) throw Error('body path not moving ' + r.id)
    const times = [0, Math.round(r.contact * .38), Math.round(r.contact * .68), r.contact, r.contact + r.stop, Math.min(r.duration, r.contact + r.stop + 110), r.duration]
    const strip = Buffer.alloc(stripWidth * times.length * stripHeight * 4)
    const effectDiffs = [], petCounts = []
    for (let f = 0; f < times.length; f++) {
      const frame = renderFrame(api, canvas, r, art, times[f], stripWidth, stripHeight)
      const plain = renderFrame(api, canvas, {...r, fx: []}, art, times[f], stripWidth, stripHeight)
      effectDiffs.push(diffPixels(frame.rgba, plain.rgba))
      petCounts.push(frame.petPixels)
      for (let y = 0; y < stripHeight; y++) {
        frame.rgba.copy(strip, (y * stripWidth * times.length + f * stripWidth) * 4, y * stripWidth * 4, (y + 1) * stripWidth * 4)
      }
    }
    const activeFrames = effectDiffs.filter(n => n >= 5).length
    if (activeFrames < 2 || effectDiffs.reduce((a, b) => a + b, 0) < 20) throw Error('effects not visibly composited ' + r.id + ' ' + effectDiffs.join(','))
    if (petCounts.at(-1) !== r.count) throw Error('final pet pixel count ' + r.id)
    const pngOut = encodePng(stripWidth * times.length, stripHeight, strip)
    const outPath = resolve(dir, r.id + '.png')
    write(outPath, pngOut)
    const record = {id: r.id, file: `fullstage-strips/${family}/${r.id}.png`, sha256: sha(pngOut), frames: times, duration: r.duration, contact: r.contact, hold: r.stop, part: r.part, leadCells, leadRatio: Number(leadRatio.toFixed(4)), leadOffsetPoses: leadOffsets.size, maxLeadTravel, effectDiffs, petCounts}
    index.families[family].push(record)
    index.records.push({id: r.id, family, leadCells, leadRatio: record.leadRatio, leadOffsetPoses: leadOffsets.size, maxLeadTravel, effectDiffs})
    total++
  }
}
if (total !== 68) throw Error('total ' + total)
index.total = total
write(resolve(here, 'fullstage-strips-index.json'), JSON.stringify(index, null, 2) + '\n')
console.log('Generated', total, 'full-stage effect-composited strips')
