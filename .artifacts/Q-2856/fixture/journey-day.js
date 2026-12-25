import {PIECES} from './pieces.js'

export const RECORD_VERSION = 1
export const SAMPLE_DAY_ID = 'harbour-morning'
export const EXISTING_MODELS = Object.freeze(PIECES.map(piece => piece.route))
export const DAY_KINDS = Object.freeze(['lesson', 'visit', 'trial', 'shop', 'owner', 'box'])
export const PHASES = Object.freeze(['fit', 'lacquer', 'fill', 'gold'])

function freeze(value) {
  if (!value || typeof value !== 'object' || Object.isFrozen(value)) return value
  for (const key of Object.keys(value)) freeze(value[key])
  return Object.freeze(value)
}

const farewells = {
  fit: 'The pieces sit closer together now.',
  lacquer: 'Your brush is steadier than I remember.',
  fill: 'It feels smoother under my thumb this time.',
  gold: 'The gold catches more light this time.',
  flat: 'I knew it was in good hands.',
}

export const SAMPLE_JOURNEY = freeze({
  days: [
    {
      id: 'harbour-morning',
      kind: 'shop',
      week: 1,
      weekday: 4,
      visitor: 'ferry',
      line: 'An enormous gull.',
      offers: [{piece: 'river'}, {piece: 'saucer'}],
      next: 'Someone left flour on the bell.',
      aside: "I\u2019ll come back for it tomorrow.",
    },
    {
      id: 'bakery-morning',
      kind: 'shop',
      week: 1,
      weekday: 5,
      visitor: 'baker',
      line: 'Is that a new brush?',
      offers: [{carry: true}, {piece: 'river'}],
      next: 'There is salt on the wrapping.',
    },
    {
      id: 'harbour-return',
      kind: 'shop',
      week: 1,
      weekday: 6,
      visitor: 'ferry',
      line: 'Same gull, same bowl.',
      offers: [{carry: true}, {piece: 'pear-saucer'}],
      next: 'One last parcel rests on the bench.',
    },
  ],
  visitors: [
    {id: 'ferry', name: 'Bo', knock: 'two-knocks', exit: 'I can eat my soup on deck again.', farewells},
    {id: 'baker', name: 'Tomas', knock: 'one-knock', exit: 'I can take it from here.', farewells},
  ],
  pieces: [
    {id: 'river', model: 'bowl', label: 'Bowl'},
    {id: 'saucer', model: 'honey-dip', label: 'Honey dip'},
  ],
})

export class JourneyDayError extends Error {
  constructor(code, message, detail = {}) {
    super(message)
    this.name = 'JourneyDayError'
    this.code = code
    this.detail = detail
  }
}

function fail(code, message, detail = {}) {
  throw new JourneyDayError(code, message, detail)
}

function nonEmptyString(value) {
  return typeof value === 'string' && value.length > 0
}

function positiveInteger(value) {
  return Number.isInteger(value) && value >= 1
}

function indexCollection(data, name) {
  if (!data || typeof data !== 'object' || !Array.isArray(data[name])) {
    fail('invalid-data', `data.${name} must be an array`, {collection: name})
  }
  const map = new Map()
  for (const item of data[name]) {
    if (!item || typeof item !== 'object' || !nonEmptyString(item.id)) {
      fail('invalid-data', `${name} entry needs a non-empty id`, {collection: name})
    }
    if (map.has(item.id)) {
      const kind = name.replace(/s$/, '')
      fail(`duplicate-${kind}`, `duplicate ${kind} id: ${item.id}`, {collection: name, id: item.id})
    }
    map.set(item.id, item)
  }
  // Days may use a model directly or give a particular piece its own name.
  if (name === 'pieces') {
    for (const {route, label} of PIECES) {
      if (!map.has(route)) map.set(route, {id: route, model: route, label})
    }
  }
  return map
}

function validatePieces(pieces) {
  for (const piece of pieces.values()) {
    if (!EXISTING_MODELS.includes(piece.model)) {
      fail('unknown-model', `unknown model for piece ${piece.id}: ${String(piece.model)}`, {piece: piece.id, model: piece.model})
    }
    if (!nonEmptyString(piece.label)) {
      fail('invalid-piece', `piece ${piece.id} needs a non-empty label`, {piece: piece.id})
    }
  }
}

function validateVisitors(visitors) {
  for (const visitor of visitors.values()) {
    for (const field of ['name', 'knock', 'exit']) {
      if (!nonEmptyString(visitor[field])) {
        fail('invalid-visitor', `visitor ${visitor.id} needs a non-empty ${field}`, {visitor: visitor.id, field})
      }
    }
  }
}

function validateOffer(offer, dayId, index, pieces, visitors, days) {
  if (!offer || typeof offer !== 'object') {
    fail('invalid-offer', `day ${dayId} offer ${index} must be an object`, {day: dayId, index})
  }
  if (!nonEmptyString(offer.piece) || !pieces.has(offer.piece)) {
    fail('unknown-piece', `unknown piece for day ${dayId} offer ${index}: ${String(offer.piece)}`, {day: dayId, index, piece: offer.piece})
  }
  if (offer.visitor !== undefined && !visitors.has(offer.visitor)) {
    fail('unknown-visitor', `unknown offer visitor for day ${dayId} offer ${index}: ${String(offer.visitor)}`, {day: dayId, index, visitor: offer.visitor})
  }
  if (offer.dueDay !== undefined) {
    if (!nonEmptyString(offer.dueDay) || !days.has(offer.dueDay)) {
      fail('unknown-due-day', `unknown dueDay for day ${dayId} offer ${index}: ${String(offer.dueDay)}`, {day: dayId, index, dueDay: offer.dueDay})
    }
  }
  if (offer.tier !== undefined && !positiveInteger(offer.tier)) {
    fail('invalid-tier', `offer tier for day ${dayId} offer ${index} must be a positive integer`, {day: dayId, index, tier: offer.tier})
  }
}

// A carried parcel keeps the previous morning's second job ID and piece.
function parcelSource(day, index, previous) {
  const offer = day.offers[index]
  if (!offer?.carry) return {offer, origin: day.id, slot: index}
  if (index !== 0 || !previous?.offers[1] || offer.carry !== true || offer.piece !== undefined) {
    fail('invalid-carry', 'only the first job can carry the previous waiting parcel', {day: day.id, index})
  }
  return {offer: previous.offers[1], origin: previous.id, slot: 1}
}

function validateDay(day, visitors, pieces, days, previous) {
  if (!nonEmptyString(day.id)) fail('invalid-day', 'day needs a non-empty id')
  if (!DAY_KINDS.includes(day.kind)) fail('invalid-kind', `unknown day kind for ${day.id}: ${String(day.kind)}`, {day: day.id, kind: day.kind})
  if (!positiveInteger(day.week)) fail('invalid-week', `day ${day.id} week must be a positive integer`, {day: day.id, week: day.week})
  if (!Number.isInteger(day.weekday) || day.weekday < 1 || day.weekday > 7) fail('invalid-weekday', `day ${day.id} weekday must be 1 to 7`, {day: day.id, weekday: day.weekday})
  if (!nonEmptyString(day.visitor) || !visitors.has(day.visitor)) {
    fail('unknown-visitor', `unknown visitor for day ${day.id}: ${String(day.visitor)}`, {day: day.id, visitor: day.visitor})
  }
  if (typeof day.line !== 'string') fail('invalid-line', `day ${day.id} line must be a string`, {day: day.id})
  if (typeof day.next !== 'string') fail('invalid-next', `day ${day.id} next must be a string`, {day: day.id})
  if (!Array.isArray(day.offers) || day.offers.length === 0) fail('invalid-offers', `day ${day.id} needs at least one offer`, {day: day.id})
  day.offers.forEach((_, index) => {
    const {offer} = parcelSource(day, index, previous)
    validateOffer(offer, day.id, index, pieces, visitors, days)
  })
  if (day.phase !== undefined && !PHASES.includes(day.phase)) fail('invalid-phase', `day ${day.id} has unknown phase: ${String(day.phase)}`, {day: day.id, phase: day.phase})
  if (day.optional !== undefined && typeof day.optional !== 'boolean') fail('invalid-optional', `day ${day.id} optional must be boolean`, {day: day.id})
  if (day.recall !== undefined && (!nonEmptyString(day.recall) || !days.has(day.recall))) {
    fail('unknown-recall', `unknown recall day for ${day.id}: ${String(day.recall)}`, {day: day.id, recall: day.recall})
  }
  if (day.deal !== undefined) {
    if (!day.deal || typeof day.deal !== 'object') fail('invalid-deal', `day ${day.id} deal must be an object`, {day: day.id})
    if (!Number.isFinite(day.deal.multiplier) || day.deal.multiplier <= 0) fail('invalid-deal', `day ${day.id} deal multiplier must be positive`, {day: day.id})
    if (!nonEmptyString(day.deal.flag)) fail('invalid-deal', `day ${day.id} deal flag must be a non-empty id`, {day: day.id})
    if (day.deal.finish !== 'hidden') fail('invalid-deal', `day ${day.id} deal finish must be hidden`, {day: day.id})
  }
}

export function validateJourneyData(data = SAMPLE_JOURNEY) {
  if (!data || typeof data !== 'object') fail('invalid-data', 'journey data must be an object')
  const pieces = indexCollection(data, 'pieces')
  const visitors = indexCollection(data, 'visitors')
  const days = indexCollection(data, 'days')
  validatePieces(pieces)
  validateVisitors(visitors)
  let previous
  for (const day of days.values()) {
    validateDay(day, visitors, pieces, days, previous)
    previous = day
  }
  return true
}

export function jobIdFor(dayId, offerIndex) {
  if (!nonEmptyString(dayId)) fail('invalid-id', 'day id must be a non-empty string')
  if (!Number.isInteger(offerIndex) || offerIndex < 0) fail('invalid-index', 'offer index must be a non-negative integer')
  return `${dayId}:${offerIndex}`
}

function copyVisitor(visitor) {
  return {id: visitor.id, name: visitor.name, knock: visitor.knock, exit: visitor.exit}
}

function copyPiece(piece) {
  return {id: piece.id, model: piece.model, label: piece.label}
}

export function resolveDay(dayId = SAMPLE_DAY_ID, data = SAMPLE_JOURNEY) {
  validateJourneyData(data)
  if (!nonEmptyString(dayId)) fail('unknown-day', `unknown day: ${String(dayId)}`, {day: dayId})
  const dayIndex = data.days.findIndex(day => day.id === dayId)
  const visitors = new Map(data.visitors.map(visitor => [visitor.id, visitor]))
  const pieces = indexCollection(data, 'pieces')
  const day = data.days[dayIndex]
  if (!day) fail('unknown-day', `unknown day: ${dayId}`, {day: dayId})
  const resolved = {
    id: day.id,
    kind: day.kind,
    week: day.week,
    weekday: day.weekday,
    visitor: copyVisitor(visitors.get(day.visitor)),
    line: day.line,
    next: day.next,
    offers: day.offers.map((_, index) => {
      const {offer, origin, slot} = parcelSource(day, index, data.days[dayIndex - 1])
      const resolvedOffer = {
        jobId: jobIdFor(origin, slot),
        origin,
        index,
        piece: copyPiece(pieces.get(offer.piece)),
      }
      if (offer.visitor !== undefined) resolvedOffer.visitor = copyVisitor(visitors.get(offer.visitor))
      if (offer.dueDay !== undefined) resolvedOffer.dueDay = offer.dueDay
      if (offer.tier !== undefined) resolvedOffer.tier = offer.tier
      return resolvedOffer
    }),
  }
  if (day.aside !== undefined) resolved.aside = day.aside
  if (day.phase !== undefined) resolved.phase = day.phase
  if (day.optional !== undefined) resolved.optional = day.optional
  if (day.recall !== undefined) resolved.recall = day.recall
  if (day.deal !== undefined) resolved.deal = {multiplier: day.deal.multiplier, flag: day.deal.flag, finish: day.deal.finish}
  return resolved
}

export function createRecord(overrides = {}) {
  return {
    version: RECORD_VERSION,
    day: null,
    scene: null,
    jobs: [],
    active: null,
    shelf: 1,
    weeksHere: 0,
    trial: [],
    qualifying: 0,
    coins: 0,
    due: 0,
    weeklyNet: 0,
    settled: [],
    owned: [],
    equipped: [],
    flags: {},
    buttons: 0,
    turnsLeft: 0,
    helpedToday: false,
    lessonsGiven: 0,
    visitor: null,
    line: '',
    next: '',
    offers: [],
    ...overrides,
  }
}

export function replaceDayRecord(current = createRecord(), dayId = SAMPLE_DAY_ID, data = SAMPLE_JOURNEY) {
  if (!current || typeof current !== 'object') fail('invalid-record', 'current save must be a record object')
  if (current.version !== RECORD_VERSION) fail('unsupported-version', `unsupported record version: ${String(current.version)}`, {version: current.version})
  const resolved = resolveDay(dayId, data)
  return {
    ...current,
    day: resolved.id,
    visitor: resolved.visitor,
    line: resolved.line,
    next: resolved.next,
    offers: resolved.offers,
  }
}

export function recordOffer(record, jobId) {
  if (!record || !Array.isArray(record.offers)) return null
  return record.offers.find(offer => offer.jobId === jobId) ?? null
}

export function jobIds(record) {
  return Array.isArray(record?.offers) ? record.offers.map(offer => offer.jobId) : []
}
