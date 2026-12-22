import {readFileSync as read, writeFileSync as write, existsSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {inflateSync} from 'node:zlib'
import {fileURLToPath} from 'node:url'
import {dirname, resolve} from 'node:path'
import motion from '../../../../Q-2529/src/motion.js'

const here = dirname(fileURLToPath(import.meta.url))
const batch = resolve(here, '..')
const q2530 = resolve(batch, '../..')
const manifestPath = resolve(q2530, 'EXPECTED-POD2.json')
const manifest = JSON.parse(read(manifestPath, 'utf8'))
const families = ['speck', 'moocalf', 'mistling', 'axlet']
const artRoot = 'C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/'
const sha = data => createHash('sha256').update(data).digest('hex')

function rgba(name) {
  const data = read(name)
  const w = data.readUInt32BE(16), h = data.readUInt32BE(20)
  const channels = {2: 3, 6: 4}[data[25]]
  if (!channels || data[24] !== 8 || data[28]) throw Error('PNG format ' + name)
  const idat = []
  for (let i = 8; i < data.length;) {
    const n = data.readUInt32BE(i)
    if (data.toString('ascii', i + 4, i + 8) === 'IDAT') idat.push(data.subarray(i + 8, i + 8 + n))
    i += n + 12
  }
  const raw = inflateSync(Buffer.concat(idat)), stride = w * channels
  let p = 0
  const out = Buffer.alloc(stride * h)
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

const summary = {manifest: manifestPath.replaceAll('\\', '/'), manifest_sha256: sha(read(manifestPath)), families: {}, records: []}
let total = 0
for (const family of families) {
  const file = resolve(batch, family + '.json')
  const data = JSON.parse(read(file, 'utf8'))
  const expected = manifest[family]
  if (data.recipes.length !== 17 || expected.length !== 17) throw Error('coverage ' + family)
  const ids = data.recipes.map(r => r.id)
  if (JSON.stringify(ids) !== JSON.stringify(expected.map(r => r.id))) throw Error('ids ' + family)
  if (new Set(ids).size !== ids.length) throw Error('duplicate ids ' + family)
  if (new Set(data.recipes.map(r => JSON.stringify(r.path))).size !== 17) throw Error('duplicate paths ' + family)
  if (new Set(Object.values(data.visual).map(v => JSON.stringify([v.made_of, v.carries, v.leads_with, v.distinctive]))).size !== 17) throw Error('duplicate visual ' + family)
  summary.families[family] = {id_count: ids.length, file_sha256: sha(read(file)), visual_unique: 17, paths_unique: 17}
  for (const r of data.recipes) {
    if (r.duration > 2800) throw Error('long ' + r.id)
    if (!r.path.every((p, i) => p.slice(0, 6).every(Number.isInteger) && (!i || p[0] > r.path[i - 1][0]))) throw Error('path ' + r.id)
    const manifestRow = expected.find(row => row.id === r.id)
    const filePath = artRoot + manifestRow.sprite.slice('art/creatures/'.length)
    const png = read(filePath)
    const hash = sha(png)
    if (hash !== manifestRow.sha256 || hash !== r.sha256) throw Error('hash ' + r.id)
    const {out, w, h, channels} = rgba(filePath)
    if (w !== 100 || h !== 100 || channels !== 4) throw Error('size ' + r.id)
    const raw = new Uint32Array(out.buffer, out.byteOffset, 10000)
    let count = 0, last = 0
    for (let i = 0; i < raw.length; i++) {
      if (!(raw[i] >>> 24)) { raw[i] = 0; continue }
      count++; last = i
    }
    const base = 1 + Math.floor(last / 100)
    if (count !== r.count || base !== r.base) throw Error(`pixel-metrics ${r.id} ${count}/${base} vs ${r.count}/${r.base}`)
    const art = motion.prepare(r, raw), buf = new Uint32Array(220 * 156), seen = new Set()
    let prior = '', min = 99999, hold
    for (let t = 0; t <= r.duration; t++) {
      const p = motion.sample(r, t), key = [p.x, p.y, p.open, p.dx, p.dy].join()
      if (t === r.contact) hold = key
      if (t >= r.contact && t <= r.contact + r.stop && key !== hold) throw Error(`unstable-hold ${r.id} ${t}`)
      if (key === prior && t !== r.duration && t !== r.contact) continue
      const n = motion.renderPet(r, art, p, buf, 220, 156, 110, 132)
      if (t >= r.contact && t <= r.contact + r.stop) min = Math.min(n, min)
      seen.add(key); prior = key
    }
    if (!hold || min !== count) throw Error(`contact-pixels ${r.id} ${min}/${count}`)
    const record = {id: r.id, family, hash, ms: r.duration, poses: seen.size, contact: r.contact, hold: r.stop, contactPixels: min, sourcePixels: count, base, stage: manifestRow.stage}
    summary.records.push(record)
    total++
  }
}
if (total !== 68) throw Error('total ' + total)
summary.total = total
write(resolve(here, 'pixels.json'), JSON.stringify(summary, null, 2) + '\n')
console.log('Verified', total, 'native-pixel records')
