import {PIECES} from './pieces.js'

export const SHELF = ['02', '06', '08', '12', '14', '17', '20', '24', '25', '26', '31', '34']
export const SHELF_META = {
  '02': {label: 'Blue stripe', level: 1},
  '06': {label: 'Pebble dish', level: 1},
  '08': {label: 'Rice bowl', level: 2},
  '12': {label: 'Poppy pot', level: 2},
  '14': {label: 'River plate', level: 3},
  '17': {label: 'Star bowl', level: 3},
  '20': {label: 'Shell dish', level: 4},
  '24': {label: 'Leaf bowl', level: 4},
  '25': {label: 'Tall vase', level: 5},
  '26': {label: 'Lantern jar', level: 5},
  '31': {label: 'Heron dish', level: 6},
  '34': {label: 'Incense jar', level: 6},
}

export const SHELF_TURNS_BASE = '/shelf-turns'
export const FRAME_WIDTH = 800
export const FRAME_HEIGHT = 600
export const TURN_FRAMES = 72
export const MENDING_FRAMES = 16
export const TURN_STEP = Math.PI * 2 / TURN_FRAMES
export const DRAG_RADIANS_PER_PIXEL = 0.009
export const ARROW_RADIANS = 0.28
export const TURN_EASE_RATE = 14
export const MENDING_DURATION_MS = 600
export const NEAR_MARGIN = 240
export const MAX_DECODED_BYTES = 150_000_000
export const FRAME_BYTES = FRAME_WIDTH * FRAME_HEIGHT * 4
export const MAX_CACHED_FRAMES = Math.floor(MAX_DECODED_BYTES / FRAME_BYTES)

export const PLAYABLE_PIECES = PIECES.map(({hash, route, label}) => ({
  key: hash, route, label, href: 'mend.html?piece=' + route,
}))
export const PLAYABLE_SHELF_ROWS = PLAYABLE_PIECES
  .filter(piece => SHELF.includes(piece.route))
  .map(piece => piece.route)

export function playableForShelfRow(id) {
  return PLAYABLE_SHELF_ROWS.includes(id) ? PLAYABLE_PIECES.find(piece => piece.route === id) : null
}

export function frameUrl(id, kind, index) {
  return `${SHELF_TURNS_BASE}/${id}/${kind}/${String(index).padStart(2, '0')}.webp`
}

export function frameKey(id, kind, index) {
  return `${id}/${kind}/${index}`
}

export function wrapYaw(yaw) {
  const full = Math.PI * 2
  return ((yaw % full) + full) % full
}

export function yawToFrame(yaw) {
  return Math.round(wrapYaw(yaw) / TURN_STEP) % TURN_FRAMES
}

export function shortestTurnToFront(yaw) {
  const full = Math.PI * 2
  const wrapped = wrapYaw(yaw)
  if (wrapped < 1e-12 || full - wrapped < 1e-12) return yaw
  return wrapped <= Math.PI ? yaw - wrapped : yaw + (full - wrapped)
}

export function frameDistance(a, b, count = TURN_FRAMES) {
  const raw = Math.abs(a - b) % count
  return Math.min(raw, count - raw)
}

export function nearestFrameOrder(center, count = TURN_FRAMES) {
  const start = ((Math.round(center) % count) + count) % count
  const order = [start]
  const seen = new Set(order)
  for (let step = 1; order.length < count; step++) {
    const ahead = (start + step) % count
    if (!seen.has(ahead)) {
      seen.add(ahead)
      order.push(ahead)
    }
    if (order.length < count) {
      const behind = (start - step + count) % count
      if (!seen.has(behind)) {
        seen.add(behind)
        order.push(behind)
      }
    }
  }
  return order
}

function orderRank(center, frame, count = TURN_FRAMES) {
  const start = ((Math.round(center) % count) + count) % count
  const ahead = (frame - start + count) % count
  if (ahead === 0) return 0
  const behind = count - ahead
  return ahead <= behind ? ahead * 2 - 1 : behind * 2
}

export function gestureDirection(dx, dy, threshold = 8) {
  if (Math.hypot(dx, dy) < threshold) return 'pending'
  return Math.abs(dy) > Math.abs(dx) ? 'scroll' : 'turn'
}

export function selectNearPieces(cards, viewport, margin = NEAR_MARGIN) {
  const top = viewport.top ?? 0
  const left = viewport.left ?? 0
  const bottom = viewport.bottom ?? (top + (viewport.height ?? 0))
  const right = viewport.right ?? (left + (viewport.width ?? 0))
  const near = []
  for (const [index, card] of cards.entries()) {
    const rect = card.rect ?? card
    const dx = rect.right < left ? left - rect.right : rect.left > right ? rect.left - right : 0
    const dy = rect.bottom < top ? top - rect.bottom : rect.top > bottom ? rect.top - bottom : 0
    const distance = Math.hypot(dx, dy)
    if (distance <= margin) near.push({id: card.id, distance, index})
  }
  near.sort((a, b) => a.distance - b.distance || a.index - b.index)
  return near.map(entry => entry.id)
}

function releaseFrame(frame) {
  if (!frame) return
  try {
    if (typeof frame.close === 'function') frame.close()
    else if (typeof frame.release === 'function') frame.release()
  } catch {}
}

export class FrameCache {
  constructor({limitBytes = MAX_DECODED_BYTES, frameBytes = FRAME_BYTES} = {}) {
    this.limitBytes = limitBytes
    this.frameBytes = frameBytes
    this.entries = new Map()
    this.totalBytes = 0
    this.clock = 0
    this.priorities = new Map()
    this.activePieces = new Set()
  }

  get size() {
    return this.entries.size
  }

  setPriority(pieceId, score) {
    this.priorities.set(pieceId, score)
  }

  setActivePieces(ids) {
    const next = new Set(ids)
    for (const entry of [...this.entries.values()]) {
      if (!next.has(entry.pieceId)) this.remove(entry.key)
    }
    this.activePieces = next
  }

  dropExcept(ids) {
    this.setActivePieces(ids)
  }

  has(pieceId, kind, index) {
    return this.entries.has(frameKey(pieceId, kind, index))
  }

  get(pieceId, kind, index) {
    const entry = this.entries.get(frameKey(pieceId, kind, index))
    if (entry) entry.lastUsed = ++this.clock
    return entry ?? null
  }

  framesFor(pieceId) {
    return [...this.entries.values()].filter(entry => entry.pieceId === pieceId)
  }

  put(pieceId, kind, index, frame) {
    const key = frameKey(pieceId, kind, index)
    const existing = this.entries.get(key)
    if (existing) {
      if (existing.frame !== frame) releaseFrame(frame)
      existing.lastUsed = ++this.clock
      return existing
    }
    const bytes = Number.isFinite(frame?.bytes)
      ? frame.bytes
      : frame?.width && frame?.height
        ? frame.width * frame.height * 4
        : this.frameBytes
    if (bytes > this.limitBytes) {
      releaseFrame(frame)
      throw new Error('frame exceeds decoded picture limit')
    }
    const entry = {key, pieceId, kind, index, frame, bytes, lastUsed: ++this.clock}
    this.entries.set(key, entry)
    this.totalBytes += bytes
    while (this.totalBytes > this.limitBytes) {
      const victim = this.pickVictim()
      if (!victim) break
      this.remove(victim.key)
    }
    return this.entries.get(key) ?? null
  }

  dropPiece(pieceId) {
    for (const entry of [...this.entries.values()]) {
      if (entry.pieceId === pieceId) this.remove(entry.key)
    }
  }

  remove(key) {
    const entry = this.entries.get(key)
    if (!entry) return
    this.entries.delete(key)
    this.totalBytes -= entry.bytes
    releaseFrame(entry.frame)
  }

  evictionScore(entry) {
    const score = this.priorities.get(entry.pieceId)?.(entry)
    return Number.isFinite(score) ? score : 0
  }

  pickVictim() {
    const all = [...this.entries.values()]
    if (!all.length) return null
    const inactive = all.filter(entry => !this.activePieces.has(entry.pieceId))
    const pool = inactive.length ? inactive : all
    let victim = pool[0]
    let best = this.evictionScore(victim)
    for (let i = 1; i < pool.length; i++) {
      const entry = pool[i]
      const score = this.evictionScore(entry)
      if (score > best || (score === best && entry.lastUsed < victim.lastUsed)) {
        victim = entry
        best = score
      }
    }
    return victim
  }
}

export class PieceView {
  constructor({id, cache, load, reducedMotion = false, maxInFlight = 4, clock}) {
    this.id = id
    this.cache = cache
    this.load = load
    this.reducedMotion = reducedMotion
    this.maxInFlight = Math.max(1, Math.floor(maxInFlight) || 4)
    this.clock = clock ?? (() => (typeof performance !== 'undefined' ? performance.now() : Date.now()))
    this.active = false
    this.touched = false
    this.phase = 'idle'
    this.mended = true
    this.desiredMended = true
    this.yaw = 0
    this.targetYaw = 0
    this.mendPos = 15
    this.mendFrom = 15
    this.mendTo = 15
    this.mendStart = 0
    this.mendDuration = 0
    this.pending = new Map()
    this.inflight = new Map()
    this.failed = new Set()
    this.epoch = 0
    this.turnWanted = {mended: false, broken: false}
    this.mendingWanted = false
    this.idleWaiters = []
    this.lastDrawnKey = null
    this.onFrame = null
    this.cache.setPriority?.(this.id, entry => this.evictionScore(entry))
  }

  isReducedMotion() {
    return typeof this.reducedMotion === 'function' ? !!this.reducedMotion() : !!this.reducedMotion
  }

  currentTurnKind() {
    return this.mended ? 'mended' : 'broken'
  }

  desiredFrame() {
    if (this.phase === 'mend') {
      const index = Math.max(0, Math.min(MENDING_FRAMES - 1, Math.round(this.mendPos)))
      return {kind: 'mending', index}
    }
    return {kind: this.mended ? 'mended' : 'broken', index: yawToFrame(this.yaw)}
  }

  start() {
    if (this.active) return
    this.active = true
    this.touched = false
    this.pending.clear()
    this.inflight.clear()
    this.failed.clear()
    this.epoch++
    this.turnWanted = {mended: false, broken: false}
    this.mendingWanted = false
    this.lastDrawnKey = null
    if (this.phase !== 'idle') {
      this.yaw = shortestTurnToFront(this.yaw)
      this.targetYaw = this.yaw
      this.phase = 'idle'
      this.mendPos = this.mended ? 15 : 0
    }
    this.ensureFront()
  }

  stop() {
    this.active = false
    this.epoch++
    this.pending.clear()
    this.inflight.clear()
    this.failed.clear()
    this.touched = false
    this.turnWanted = {mended: false, broken: false}
    this.mendingWanted = false
    this.lastDrawnKey = null
    if (this.phase !== 'idle') {
      this.yaw = shortestTurnToFront(this.yaw)
      this.targetYaw = this.yaw
      this.mended = this.desiredMended
      this.mendPos = this.mended ? 15 : 0
      this.phase = 'idle'
    }
    this.cache.dropPiece(this.id)
    this.notifyIdle()
  }

  touch() {
    if (!this.active) return
    this.touched = true
    this.ensureTurn(this.currentTurnKind())
    this.requestDesiredIfNeeded()
  }

  retryFailed() {
    if (!this.active || !this.failed.size) return
    this.failed.clear()
    this.turnWanted = {mended: false, broken: false}
    this.requestDesiredIfNeeded()
  }

  turnBy(delta) {
    if (!this.active) return false
    this.touch()
    if (this.phase !== 'idle') return false
    this.targetYaw += delta
    this.requestDesiredIfNeeded()
    return true
  }

  dragBy(pixels) {
    return this.turnBy(pixels * DRAG_RADIANS_PER_PIXEL)
  }

  keyBy(delta) {
    return this.turnBy(delta)
  }

  toggle(now = this.clock()) {
    this.desiredMended = !this.desiredMended
    if (this.isReducedMotion()) {
      this.phase = 'idle'
      this.yaw = shortestTurnToFront(this.yaw)
      this.targetYaw = this.yaw
      this.mended = this.desiredMended
      this.mendPos = this.mended ? 15 : 0
      this.mendFrom = this.mendPos
      this.mendTo = this.mendPos
      this.mendDuration = 0
      this.ensureFront()
      if (this.active && this.touched) this.ensureTurn(this.currentTurnKind())
      this.requestDesiredIfNeeded()
      return
    }
    if (this.phase === 'idle') {
      this.phase = 'turn'
      this.targetYaw = shortestTurnToFront(this.yaw)
      this.ensureMending(this.desiredMended)
      this.ensureFront()
      this.requestDesiredIfNeeded()
      if (Math.abs(this.targetYaw - this.yaw) <= 1e-9) this.beginMend(now)
      return
    }
    if (this.phase === 'turn') {
      if (this.desiredMended === this.mended) {
        this.phase = 'idle'
        this.targetYaw = this.yaw
        this.ensureFront()
      } else {
        this.ensureMending(this.desiredMended)
      }
      return
    }
    if (this.phase === 'mend') {
      const target = this.desiredMended ? MENDING_FRAMES - 1 : 0
      this.mendFrom = this.mendPos
      this.mendTo = target
      this.mendDuration = Math.max(1, MENDING_DURATION_MS * Math.abs(target - this.mendFrom) / (MENDING_FRAMES - 1))
      this.mendStart = now
      this.ensureMending(this.desiredMended)
      this.requestDesiredIfNeeded()
    }
  }

  beginMend(now) {
    if (this.desiredMended === this.mended) {
      this.phase = 'idle'
      this.ensureFront()
      return
    }
    this.phase = 'mend'
    this.mendFrom = this.desiredMended ? 0 : MENDING_FRAMES - 1
    this.mendTo = this.desiredMended ? MENDING_FRAMES - 1 : 0
    this.mendPos = this.mendFrom
    this.mendDuration = MENDING_DURATION_MS
    this.mendStart = now
    this.ensureMending(this.desiredMended)
    this.requestDesiredIfNeeded()
  }

  finishMend() {
    this.mended = this.desiredMended
    this.mendPos = this.mended ? MENDING_FRAMES - 1 : 0
    this.phase = 'idle'
    this.yaw = shortestTurnToFront(this.yaw)
    this.targetYaw = this.yaw
    this.ensureFront()
    if (this.active && this.touched) this.ensureTurn(this.currentTurnKind())
    this.requestDesiredIfNeeded()
  }

  advance(dt, now = this.clock()) {
    if (!this.active) return
    const step = Math.max(0, dt ?? 0)
    if (this.phase !== 'mend') {
      if (Math.abs(this.targetYaw - this.yaw) > 1e-9) {
        const k = 1 - Math.exp(-step * TURN_EASE_RATE)
        this.yaw += (this.targetYaw - this.yaw) * k
        if (Math.abs(this.targetYaw - this.yaw) < 0.0005) this.yaw = this.targetYaw
      } else {
        this.yaw = this.targetYaw
      }
      if (this.phase === 'turn' && Math.abs(this.targetYaw - this.yaw) <= 1e-9) {
        if (this.desiredMended === this.mended) {
          this.phase = 'idle'
          this.ensureFront()
        } else {
          this.beginMend(now)
        }
      }
    } else {
      const elapsed = Math.max(0, now - this.mendStart)
      if (this.mendDuration <= 0 || elapsed >= this.mendDuration) {
        this.mendPos = this.mendTo
        this.finishMend()
      } else {
        this.mendPos = this.mendFrom + (this.mendTo - this.mendFrom) * (elapsed / this.mendDuration)
      }
    }
    this.requestDesiredIfNeeded()
  }

  ensureFront() {
    if (!this.active) return
    this.queueFrame(this.mended ? 'mended' : 'broken', 0, 0)
  }

  ensureTurn(kind) {
    if (!this.active) return
    if (!this.turnWanted[kind]) {
      this.turnWanted[kind] = true
      for (let i = 0; i < TURN_FRAMES; i++) this.queueFrame(kind, i, 2, true)
    }
    this.pump()
  }

  ensureMending(desiredMended) {
    if (!this.active) return
    this.mendingWanted = true
    for (let i = 0; i < MENDING_FRAMES; i++) this.queueFrame('mending', i, 1, true)
    this.queueFrame(desiredMended ? 'mended' : 'broken', 0, 2, true)
    this.pump()
  }

  requestDesiredIfNeeded() {
    if (!this.active) return
    const desired = this.desiredFrame()
    if (!desired) return
    this.queueFrame(desired.kind, desired.index, 0)
  }

  queueFrame(kind, index, priority, defer = false) {
    const key = frameKey(this.id, kind, index)
    if (this.cache.has(this.id, kind, index) || this.inflight.has(key) || this.failed.has(key)) return
    const existing = this.pending.get(key)
    if (existing) {
      if (priority < existing.priority) existing.priority = priority
      return
    }
    this.pending.set(key, {key, id: this.id, kind, index, priority})
    if (!defer) this.pump()
  }

  jobScore(job) {
    let distance
    if (job.kind === 'mending') {
      const anchor = this.phase === 'mend'
        ? Math.max(0, Math.min(MENDING_FRAMES - 1, Math.round(this.mendPos)))
        : this.desiredMended ? 0 : MENDING_FRAMES - 1
      distance = Math.abs(job.index - anchor)
    } else {
      const yawFrame = yawToFrame(this.yaw)
      distance = orderRank(yawFrame, job.index)
    }
    return [job.priority, job.kind === 'mending' ? 0 : 1, distance]
  }

  nextJob() {
    let best = null
    let bestScore = null
    for (const job of this.pending.values()) {
      const score = this.jobScore(job)
      if (!best || score[0] < bestScore[0] ||
        (score[0] === bestScore[0] && (score[1] < bestScore[1] ||
          (score[1] === bestScore[1] && score[2] < bestScore[2])))) {
        best = job
        bestScore = score
      }
    }
    return best
  }

  pump() {
    if (!this.active) return
    while (this.inflight.size < this.maxInFlight && this.pending.size) {
      const job = this.nextJob()
      if (!job) break
      this.pending.delete(job.key)
      if (this.cache.has(this.id, job.kind, job.index) || this.inflight.has(job.key) || this.failed.has(job.key)) continue
      this.startLoad(job)
    }
    this.notifyIdle()
  }

  startLoad(job) {
    const epoch = this.epoch
    this.inflight.set(job.key, job)
    Promise.resolve()
      .then(() => this.load(frameUrl(this.id, job.kind, job.index), job))
      .then(frame => {
        if (epoch !== this.epoch || !this.active) {
          releaseFrame(frame)
          return
        }
        this.inflight.delete(job.key)
        if (!frame) {
          this.failed.add(job.key)
        } else {
          try {
            this.cache.put(this.id, job.kind, job.index, frame)
          } catch {
            this.failed.add(job.key)
          }
        }
        this.onFrame?.()
        this.pump()
      }, () => {
        if (epoch !== this.epoch) return
        this.inflight.delete(job.key)
        this.failed.add(job.key)
        this.onFrame?.()
        this.pump()
      })
  }

  pickFrame() {
    const desired = this.desiredFrame()
    const exact = this.cache.get(this.id, desired.kind, desired.index)
    if (exact) return exact
    const frames = this.cache.framesFor(this.id)
    if (!frames.length) return null
    const stateMendingIndex = this.mended ? MENDING_FRAMES - 1 : 0
    let best = null
    let bestScore = Infinity
    for (const entry of frames) {
      let score
      if (entry.kind === desired.kind) {
        score = entry.kind === 'mending'
          ? Math.abs(entry.index - desired.index)
          : frameDistance(entry.index, desired.index)
      } else if (entry.kind === 'mending') {
        score = 100 + Math.abs(entry.index - stateMendingIndex)
      } else if (desired.kind === 'mending') {
        score = 200 + frameDistance(entry.index, yawToFrame(this.yaw))
      } else {
        score = 300 + frameDistance(entry.index, 0)
      }
      if (score < bestScore || (score === bestScore && (!best || entry.key < best.key))) {
        best = entry
        bestScore = score
      }
    }
    return best
  }

  evictionScore(entry) {
    const desired = this.desiredFrame()
    if (entry.kind === desired.kind) {
      return entry.kind === 'mending'
        ? Math.abs(entry.index - desired.index)
        : frameDistance(entry.index, desired.index)
    }
    if (desired.kind === 'mending') return 60 + frameDistance(entry.index, yawToFrame(this.yaw))
    if (entry.kind === 'mending') return 80 + Math.abs(entry.index - (this.mended ? MENDING_FRAMES - 1 : 0))
    return 100 + frameDistance(entry.index, desired.index)
  }

  whenIdle() {
    if (this.inflight.size === 0 && this.pending.size === 0) return Promise.resolve()
    return new Promise(resolve => this.idleWaiters.push(resolve))
  }

  notifyIdle() {
    if (this.inflight.size || this.pending.size) return
    if (!this.idleWaiters.length) return
    const waiters = this.idleWaiters
    this.idleWaiters = []
    for (const resolve of waiters) resolve()
  }
}

export class ShelfActivity {
  constructor({views, cache}) {
    this.views = new Map(views.map(view => [view.id, view]))
    this.cache = cache
    this.near = new Set()
  }

  updateNear(ids) {
    const next = new Set(ids.filter(id => this.views.has(id)))
    this.cache.setActivePieces([...next])
    for (const [id, view] of this.views) {
      if (next.has(id)) {
        if (!view.active) view.start()
      } else if (view.active) {
        view.stop()
      }
    }
    this.near = next
    return [...next]
  }
}

async function fetchFrame(url) {
  const response = await fetch(url)
  if (!response.ok) throw new Error('frame ' + url + ' ' + response.status)
  return response.blob()
}

// The page for phones holds one file per turn, one picture per line; the front pictures stay loose.
export const MAX_PACKS = 4
export function createPackReader(base = 'turns', get = fetch) {
  const packs = new Map()
  async function readPack(name) {
    const response = await get(base + '/' + name + '.json')
    if (!response.ok) throw new Error('turn ' + name + ' ' + response.status)
    return response.json()
  }
  return async function read(url) {
    const [id, kind, file] = url.split('/').slice(-3)
    const index = Number.parseInt(file, 10)
    if (kind !== 'mending' && index === 0) {
      const response = await get(base + '/' + id + '-' + kind + '.webp')
      if (!response.ok) throw new Error('front ' + id + ' ' + response.status)
      return response.blob()
    }
    const name = id + '-' + kind
    const pack = packs.get(name) ?? readPack(name).catch(error => { packs.delete(name); throw error })
    packs.delete(name)
    packs.set(name, pack)
    // About 3 MB each: keep the last few, the browser still has the older ones in its own cache.
    if (packs.size > MAX_PACKS) packs.delete(packs.keys().next().value)
    const bytes = Uint8Array.from(atob((await pack)[index]), c => c.charCodeAt(0))
    return new Blob([bytes], {type: 'image/webp'})
  }
}

export function createBrowserFrameLoader(read = fetchFrame) {
  return async function load(url) {
    const blob = await read(url)
    if (typeof createImageBitmap === 'function') {
      const bitmap = await createImageBitmap(blob)
      return {
        source: bitmap,
        width: bitmap.width,
        height: bitmap.height,
        close() { bitmap.close?.() },
      }
    }
    const objectUrl = URL.createObjectURL(blob)
    const image = new Image()
    image.decoding = 'async'
    try {
      image.src = objectUrl
      if (typeof image.decode === 'function') await image.decode()
      else await new Promise((resolve, reject) => {
        image.onload = resolve
        image.onerror = () => reject(new Error('frame decode failed ' + url))
      })
    } catch (error) {
      URL.revokeObjectURL(objectUrl)
      throw error
    }
    return {
      source: image,
      width: image.naturalWidth || FRAME_WIDTH,
      height: image.naturalHeight || FRAME_HEIGHT,
      close() {
        URL.revokeObjectURL(objectUrl)
        image.src = ''
      },
    }
  }
}

function mountPlayableLinks() {
  const host = document.querySelector('#playable')
  if (!host) return
  const heading = document.createElement('h2')
  heading.textContent = 'Playable pieces'
  const list = document.createElement('div')
  list.className = 'playable-list'
  for (const piece of PLAYABLE_PIECES) {
    const item = document.createElement('div')
    item.className = 'playable-item'
    const name = document.createElement('span')
    name.className = 'playable-name'
    name.textContent = piece.label
    const link = document.createElement('a')
    link.className = 'mend-link'
    link.href = piece.href
    link.textContent = 'Mend this one'
    link.setAttribute('aria-label', 'Mend ' + piece.label.toLowerCase())
    item.append(name, link)
    list.append(item)
  }
  host.append(heading, list)
}

function mountPiece(id, {cache, load, reducedMotion}) {
  const meta = SHELF_META[id] ?? {label: id, level: 1}
  const article = document.createElement('article')
  article.className = 'piece'
  article.dataset.piece = id
  const title = document.createElement('h3')
  title.className = 'name'
  const tag = document.createElement('b')
  tag.textContent = id
  title.append(tag, document.createTextNode(' ' + meta.label))
  const stage = document.createElement('div')
  stage.className = 'stage'
  const canvas = document.createElement('canvas')
  canvas.className = 'piece-canvas'
  canvas.width = 1
  canvas.height = 1
  canvas.tabIndex = 0
  canvas.setAttribute('role', 'img')
  canvas.setAttribute('aria-label', meta.label + '. Drag sideways to turn it, or use the left and right arrow keys.')
  stage.append(canvas)
  const toggle = document.createElement('button')
  toggle.type = 'button'
  toggle.className = 'switch'
  toggle.setAttribute('role', 'switch')
  toggle.setAttribute('aria-checked', 'true')
  toggle.setAttribute('aria-label', 'Mended with gold')
  const brokenLabel = document.createElement('span')
  brokenLabel.textContent = 'Broken'
  const mendedLabel = document.createElement('span')
  mendedLabel.textContent = 'Mended with gold'
  toggle.append(brokenLabel, mendedLabel)
  article.append(title, stage, toggle)
  const view = new PieceView({id, cache, load, reducedMotion})
  let raf = 0
  let last = 0
  function render() {
    if (!view.active) return
    const entry = view.pickFrame()
    if (!entry) return
    if (entry.key === view.lastDrawnKey) return
    if (canvas.width !== FRAME_WIDTH) canvas.width = FRAME_WIDTH
    if (canvas.height !== FRAME_HEIGHT) canvas.height = FRAME_HEIGHT
    const ctx = canvas.getContext('2d', {alpha: false})
    if (!ctx) return
    try {
      ctx.drawImage(entry.frame.source, 0, 0, FRAME_WIDTH, FRAME_HEIGHT)
      view.lastDrawnKey = entry.key
      canvas.dataset.frame = entry.key
      canvas.dataset.ready = 'yes'
    } catch {}
  }
  function loop(now) {
    raf = 0
    if (!view.active) return
    if (!last) last = now
    const dt = Math.max(0, Math.min(0.05, (now - last) / 1000))
    last = now
    view.advance(dt, now)
    render()
    if (view.active) raf = requestAnimationFrame(loop)
  }
  function startView() {
    if (view.active) return
    canvas.width = FRAME_WIDTH
    canvas.height = FRAME_HEIGHT
    const ctx = canvas.getContext('2d', {alpha: false})
    ctx?.clearRect(0, 0, FRAME_WIDTH, FRAME_HEIGHT)
    view.lastDrawnKey = null
    delete canvas.dataset.ready
    delete canvas.dataset.frame
    view.onFrame = render
    view.start()
    render()
    if (!raf) {
      last = 0
      raf = requestAnimationFrame(loop)
    }
  }
  function stopView() {
    view.stop()
    if (raf) cancelAnimationFrame(raf)
    raf = 0
    last = 0
    canvas.width = 1
    canvas.height = 1
    view.lastDrawnKey = null
    delete canvas.dataset.ready
    delete canvas.dataset.frame
  }
  const syncToggle = () => {
    const on = view.desiredMended
    toggle.setAttribute('aria-checked', on ? 'true' : 'false')
    toggle.setAttribute('aria-label', on ? 'Mended with gold' : 'Broken')
  }
  const gesture = {active: false, id: null, mode: 'turn', x: 0, y: 0}
  function endDrag(e) {
    if (!gesture.active || gesture.id !== e.pointerId) return
    gesture.active = false
    try {
      canvas.releasePointerCapture?.(e.pointerId)
    } catch {}
  }
  canvas.addEventListener('pointerdown', e => {
    if (e.pointerType === 'mouse' && e.button !== 0) return
    if (gesture.active && gesture.id !== e.pointerId) return
    try {
      canvas.focus?.({preventScroll: true})
    } catch {}
    view.retryFailed()
    if (e.pointerType === 'touch') {
      gesture.active = true
      gesture.id = e.pointerId
      gesture.mode = 'pending'
      gesture.x = e.clientX
      gesture.y = e.clientY
      return
    }
    view.touch()
    gesture.active = true
    gesture.id = e.pointerId
    gesture.mode = 'turn'
    gesture.x = e.clientX
    gesture.y = e.clientY
    try {
      canvas.setPointerCapture(e.pointerId)
    } catch {}
  })
  canvas.addEventListener('pointermove', e => {
    if (!gesture.active || gesture.id !== e.pointerId) return
    const dx = e.clientX - gesture.x
    const dy = (e.clientY ?? gesture.y ?? 0) - gesture.y
    if (gesture.mode === 'pending') {
      const direction = gestureDirection(dx, dy)
      if (direction === 'pending') return
      if (direction === 'scroll') {
        gesture.active = false
        return
      }
      view.touch()
      gesture.mode = 'turn'
      gesture.x = e.clientX
      gesture.y = e.clientY
      try {
        canvas.setPointerCapture(e.pointerId)
      } catch {}
      return
    }
    gesture.x = e.clientX
    gesture.y = e.clientY
    view.dragBy(dx)
  })
  canvas.addEventListener('pointerup', endDrag)
  canvas.addEventListener('pointercancel', endDrag)
  canvas.addEventListener('lostpointercapture', endDrag)
  canvas.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') {
      view.keyBy(-ARROW_RADIANS)
      render()
      e.preventDefault()
    }
    if (e.key === 'ArrowRight') {
      view.keyBy(ARROW_RADIANS)
      render()
      e.preventDefault()
    }
  })
  toggle.addEventListener('click', () => {
    view.toggle(performance.now())
    syncToggle()
    render()
  })
  syncToggle()
  const container = document.querySelector('[data-pieces="' + meta.level + '"]')
  container?.append(article)
  return {
    id,
    card: article,
    get active() { return view.active },
    start: startView,
    stop: stopView,
    touch: () => view.touch(),
    whenIdle: () => view.whenIdle(),
    view,
  }
}

async function startShelf() {
  mountPlayableLinks()
  const cache = new FrameCache()
  const packed = document.documentElement.dataset.turns
  const load = createBrowserFrameLoader(packed ? createPackReader(packed) : undefined)
  const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches
  const views = SHELF.map(id => mountPiece(id, {cache, load, reducedMotion}))
  const activity = new ShelfActivity({views, cache})
  const update = () => {
    const cards = views.map(view => ({id: view.id, rect: view.card.getBoundingClientRect()}))
    const near = selectNearPieces(cards, {top: 0, bottom: innerHeight, left: 0, right: innerWidth}, NEAR_MARGIN)
    activity.updateNear(near)
  }
  const observer = typeof IntersectionObserver !== 'undefined'
    ? new IntersectionObserver(update, {root: null, rootMargin: NEAR_MARGIN + 'px 0px', threshold: 0})
    : null
  for (const view of views) observer?.observe(view.card)
  addEventListener('scroll', update, {passive: true})
  addEventListener('resize', update)
  update()
}

if (typeof document !== 'undefined') startShelf()
