import {readFileSync as read} from 'node:fs'
import vm from 'node:vm'
import {fileURLToPath} from 'node:url'
import {dirname, resolve} from 'node:path'
import motion from '../../../../Q-2529/src/motion.js'

const here = dirname(fileURLToPath(import.meta.url))
const stagePath = resolve(here, '../../../../Q-2529/src/stage.js')

function parseColor(value) {
  if (typeof value !== 'string' || value[0] !== '#') throw Error('unsupported color ' + value)
  const hex = value.slice(1)
  const n = parseInt(hex, 16)
  if (hex.length === 3) return hex.split('').map(ch => parseInt(ch + ch, 16)).concat(255)
  if (hex.length === 4) {
    const v = hex.split('').map(ch => parseInt(ch + ch, 16))
    return [v[0], v[1], v[2], v[3]]
  }
  if (hex.length === 6) return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 255]
  if (hex.length === 8) return [(n >> 24) & 255, (n >> 16) & 255, (n >> 8) & 255, n & 255]
  throw Error('unsupported color ' + value)
}
function composite(dst, at, src) {
  const sa = src[3] / 255
  if (!sa) return
  const da = dst[at + 3] / 255
  const oa = sa + da * (1 - sa)
  if (!oa) return
  for (let k = 0; k < 3; k++) dst[at + k] = Math.round((src[k] * sa + dst[at + k] * da * (1 - sa)) / oa)
  dst[at + 3] = Math.round(oa * 255)
}
class FakeImageData {
  constructor(width, height) {
    this.width = width
    this.height = height
    this.data = new Uint8ClampedArray(width * height * 4)
  }
}
class FakeContext {
  constructor(canvas) {
    this.canvas = canvas
    this.fillStyle = '#000000'
    this.imageSmoothingEnabled = false
  }
  fillRect(x, y, w, h) {
    x = Math.round(x); y = Math.round(y); w = Math.round(w); h = Math.round(h)
    if (w < 0) { x += w; w = -w }
    if (h < 0) { y += h; h = -h }
    const c = this.canvas, src = parseColor(this.fillStyle)
    for (let yy = Math.max(0, y); yy < Math.min(c.height, y + h); yy++) {
      for (let xx = Math.max(0, x); xx < Math.min(c.width, x + w); xx++) composite(c.pixels, (yy * c.width + xx) * 4, src)
    }
  }
  drawImage(source, x, y, w, h) {
    const c = this.canvas
    x = Math.round(x); y = Math.round(y)
    w = w === undefined ? source.width : Math.round(w)
    h = h === undefined ? source.height : Math.round(h)
    for (let yy = 0; yy < h; yy++) {
      const sy = Math.min(source.height - 1, Math.floor(yy * source.height / h))
      const dy = y + yy
      if (dy < 0 || dy >= c.height) continue
      for (let xx = 0; xx < w; xx++) {
        const sx = Math.min(source.width - 1, Math.floor(xx * source.width / w))
        const dx = x + xx
        if (dx < 0 || dx >= c.width) continue
        const si = (sy * source.width + sx) * 4
        composite(c.pixels, (dy * c.width + dx) * 4, [source.pixels[si], source.pixels[si + 1], source.pixels[si + 2], source.pixels[si + 3]])
      }
    }
  }
  createImageData(width, height) {
    return new FakeImageData(width, height)
  }
  putImageData(image, x, y) {
    const c = this.canvas
    for (let yy = 0; yy < image.height; yy++) {
      const dy = y + yy
      if (dy < 0 || dy >= c.height) continue
      for (let xx = 0; xx < image.width; xx++) {
        const dx = x + xx
        if (dx < 0 || dx >= c.width) continue
        const si = (yy * image.width + xx) * 4, di = (dy * c.width + dx) * 4
        c.pixels[di] = image.data[si]
        c.pixels[di + 1] = image.data[si + 1]
        c.pixels[di + 2] = image.data[si + 2]
        c.pixels[di + 3] = image.data[si + 3]
      }
    }
  }
}
export class FakeCanvas {
  constructor() {
    this.width = 0
    this.height = 0
    this.pixels = new Uint8ClampedArray(0)
  }
  getContext() {
    const want = this.width * this.height * 4
    if (this.pixels.length !== want) this.pixels = new Uint8ClampedArray(want)
    return new FakeContext(this)
  }
}
export function createStageRuntime() {
  const moduleBox = {exports: {}}
  const document = {createElement: tag => {
    if (tag !== 'canvas') throw Error('unexpected element ' + tag)
    return new FakeCanvas()
  }}
  const context = {
    document,
    module: moduleBox,
    round: Math.round,
    clamp: x => Math.max(0, Math.min(1, x)),
    sample: motion.sample,
    renderPet: motion.renderPet,
    console,
  }
  vm.createContext(context)
  const source = read(stagePath, 'utf8') + '\nmodule.exports={sizeScene,draw,internals:()=>({sky,stage,screen,layer,petData,W,H,X,Y,scale})}\n'
  vm.runInContext(source, context, {filename: stagePath})
  return moduleBox.exports
}
export function makeCanvas(width, height) {
  const canvas = new FakeCanvas()
  canvas.width = width
  canvas.height = height
  canvas.pixels = new Uint8ClampedArray(width * height * 4)
  return canvas
}
export function renderFrame(api, canvas, recipe, art, ms, width = 220, height = 156) {
  api.sizeScene(canvas, width, height, 1)
  const petPixels = api.draw(recipe, art, ms)
  const internals = api.internals()
  return {petPixels, rgba: Buffer.from(internals.stage.pixels), internals}
}
