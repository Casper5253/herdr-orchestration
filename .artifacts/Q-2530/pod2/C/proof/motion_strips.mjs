import {readFileSync as read, writeFileSync as write, mkdirSync, existsSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {inflateSync, deflateSync} from 'node:zlib'
import {fileURLToPath} from 'node:url'
import {dirname, resolve} from 'node:path'
import motion from '../../../../Q-2529/src/motion.js'

const here = dirname(fileURLToPath(import.meta.url))
const batch = resolve(here, '..')
const artRoot = 'C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/'
const families = ['seedling', 'fenpup', 'bubblin', 'puffcalf']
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
      const a = i % stride >= channels ? out[i - channels] : 0, b = y ? out[i - stride] : 0
      const c = y && i % stride >= channels ? out[i - stride - channels] : 0
      const pa = Math.abs(b - c), pb = Math.abs(a - c), pc = Math.abs(a + b - 2 * c)
      const f = mode === 0 ? 0 : mode === 1 ? a : mode === 2 ? b : mode === 3 ? (a + b) >> 1 : pa <= pb && pa <= pc ? a : pb <= pc ? b : c
      out[i] = raw[p++] + f
    }
  }
  return {out, w, h, channels}
}

const stripWidth = 220, stripHeight = 156, frames = 5
const bg = [24, 28, 36, 255]
mkdirSync(resolve(here, 'strips'), {recursive: true})
const index = {frames_per_strip: frames, tile: [stripWidth, stripHeight], note: 'Offline preview strips: integer-translated native sprite pixels on dark proof background; browser proof still queued.', families: {}}
for (const family of families) {
  const data = JSON.parse(read(resolve(batch, family + '.json'), 'utf8'))
  const dir = resolve(here, 'strips', family)
  mkdirSync(dir, {recursive: true})
  index.families[family] = []
  for (const r of data.recipes) {
    const png = read(artRoot + r.age + '/' + r.form + '.png')
    const {out, w, h, channels} = rgba(artRoot + r.age + '/' + r.form + '.png')
    const raw = new Uint32Array(out.buffer, out.byteOffset, 10000)
    for (let i = 0; i < raw.length; i++) if (!(raw[i] >>> 24)) raw[i] = 0
    const art = motion.prepare(r, raw), buf = new Uint32Array(stripWidth * stripHeight)
    const times = [0, Math.round(r.duration * .25), r.contact, r.contact + r.stop, r.duration]
    const canvas = Buffer.alloc(stripWidth * frames * stripHeight * 4)
    for (let x = 0; x < stripWidth * frames; x++) for (let y = 0; y < stripHeight; y++) {
      const o = (y * stripWidth * frames + x) * 4
      canvas[o] = bg[0]; canvas[o + 1] = bg[1]; canvas[o + 2] = bg[2]; canvas[o + 3] = bg[3]
    }
    for (let f = 0; f < frames; f++) {
      const p = motion.sample(r, times[f])
      motion.renderPet(r, art, p, buf, stripWidth, stripHeight, 110, 132)
      for (let y = 0; y < stripHeight; y++) for (let x = 0; x < stripWidth; x++) {
        const v = buf[y * stripWidth + x]
        if (!v) continue
        const o = (y * stripWidth * frames + f * stripWidth + x) * 4
        canvas[o] = v & 255; canvas[o + 1] = (v >>> 8) & 255; canvas[o + 2] = (v >>> 16) & 255; canvas[o + 3] = (v >>> 24) & 255
      }
    }
    const pngOut = encodePng(stripWidth * frames, stripHeight, canvas)
    const outPath = resolve(dir, r.id + '.png')
    write(outPath, pngOut)
    index.families[family].push({id: r.id, file: `strips/${family}/${r.id}.png`, sha256: sha(pngOut), frames: times, duration: r.duration, contact: r.contact, hold: r.stop})
  }
}
write(resolve(here, 'strips-index.json'), JSON.stringify(index, null, 2) + '\n')
console.log('Generated', families.reduce((n, f) => n + index.families[f].length, 0), 'offline preview strips')
