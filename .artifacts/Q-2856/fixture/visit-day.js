import {resolveDay} from './journey-day.js'
import {createJourneySave} from './journey-save.js'
import {farewellOutcome} from './journey-farewell.js'
import {meanFour} from './journey-shelf.js'

// Resolve once. The mat and the save must refer to the same parcel, even
// when a day uses two copies of the same model or an offer has its own visitor.
export function visitForDay({hash,dayId,data,wrapping,payment}){
  const day=resolveDay(dayId,data)
  const [parcel,waiting]=day.offers
  const index=data.days.findIndex(entry=>entry.id===dayId)
  return {
    hash,visitor:parcel.visitor??day.visitor,line:day.line,
    wrapping:parcel.origin===day.id?wrapping:'parcel',
    piece:parcel.piece.model,route:parcel.piece.model,payment,day,jobId:parcel.jobId,waiting,
    data,nextDayId:data.days[index+1]?.id
  }
}

// Access storage inside the adapter so a blocked localStorage getter goes
// through the same save failure path as a blocked read or write.
const browserStorage={
  getItem:key=>globalThis.localStorage.getItem(key),
  setItem:(key,value)=>globalThis.localStorage.setItem(key,value)
}

// The same visit link opens the last saved morning. An existing payout
// (including one saved before the calendar existed) goes straight to the mat.
export function resumeVisit(entry,storage=browserStorage){
  if(!entry?.day)return entry
  const {record}=createJourneySave(storage).load()
  const visit=entry.data.days.some(day=>day.id===record.day)
    ? visitForDay({...entry,dayId:record.day})
    : entry
  return record.settled.includes(visit.jobId)?{...visit,returned:true}:visit
}

function morningRecord(record,visit){
  const {day,jobId}=visit
  const jobs=record.jobs.slice()
  for(const offer of day.offers){
    const index=jobs.findIndex(job=>job?.id===offer.jobId)
    const previous=jobs[index]
    const job={
      id:offer.jobId,origin:offer.origin,piece:offer.piece.id,visitor:(offer.visitor??day.visitor).id,
      state:'waiting',phase:'fit',paid:0,...previous,tier:previous?.tier??offer.tier??record.shelf??1
    }
    if(offer.dueDay!==undefined)job.dueDay=offer.dueDay
    if(job.id===jobId){
      job.state='active'
      // Older calendars left a pear saucer in the slot now used by Bo.
      job.piece=offer.piece.id
      job.visitor=visit.visitor.id
      job.phase='fit'
    }
    if(index<0)jobs.push(job)
    else jobs[index]=job
  }
  return {
    ...record,day:day.id,visitor:day.visitor,line:day.line,next:day.next,offers:day.offers,
    jobs,active:jobId,scene:'morning'
  }
}

export function startTomorrow(visit,storage=browserStorage){
  if(!visit.nextDayId||!visit.waiting)return false
  const save=createJourneySave(storage)
  const {record}=save.load()
  if(record.day!==visit.day.id||!record.settled.includes(visit.jobId))return false
  const next=visitForDay({...visit,dayId:visit.nextDayId})
  if(next.jobId!==visit.waiting.jobId||record.settled.includes(next.jobId))return false
  return save.commit(morningRecord(record,next)).written
}

function commitVisit(visit,grades,storage){
  const {jobId,payment}=visit
  const save=createJourneySave(storage)
  const {record}=save.load()
  const scores=grades.map(grade=>grade*100)
  if(record.settled.includes(jobId))return save.commitJob(record,jobId,scores)
  const morning=morningRecord(record,visit)
  const active=morning.jobs.find(job=>job?.id===jobId)
  active.phase='gold'
  active.model=visit.piece
  // The original bowl alone uses mend.js's private default settings.
  const fit=visit.fit??(visit.piece==='bowl'?{radius:.0027,tolerance:4}:null)
  if(fit)active.fitAllowance={radius:fit.radius,tolerance:fit.tolerance}
  const mark=meanFour(scores)
  const coins=payment.base+active.tier+(mark>=85?4:mark>=65?2:0)
  return save.commitJob(morning,jobId,scores,{coins})
}

export function settleVisit(visit,grades,storage=browserStorage){
  const result=commitVisit(visit,grades,storage)
  const outcome=farewellOutcome(result.record,visit.jobId,visit.data.pieces)
  const visitor=visit.data.visitors.find(entry=>entry.id===visit.visitor.id)
  return {...result,farewell:visitor.farewells?.[outcome]??visitor.exit}
}
