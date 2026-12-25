import {createRecord, RECORD_VERSION} from './journey-day.js'

export const SAVE_KEY='kintsugi.journey.record.v1'
export const QUARANTINE_KEY='kintsugi.journey.record.v1.quarantine'
const QUARANTINE_SLOTS=5

export class JourneySaveError extends Error{
  constructor(code,message,detail={}){
    super(message)
    this.name='JourneySaveError'
    this.code=code
    this.detail=detail
  }
}
function fail(code,message,detail={}){throw new JourneySaveError(code,message,detail)}
function validStorage(storage){
  if(!storage||typeof storage.getItem!=='function'||typeof storage.setItem!=='function')fail('invalid-storage','storage must provide getItem and setItem')
}
function validRecord(record){
  return !!record&&typeof record==='object'&&record.version===RECORD_VERSION&&Array.isArray(record.jobs)&&Array.isArray(record.settled)&&Number.isFinite(record.coins)&&Number.isFinite(record.buttons)
}
const WEEK_FIELD_DEFAULTS=Object.freeze({
  shelf:1,
  weeksHere:0,
  trial:Object.freeze([]),
  qualifying:0,
  due:0,
  weeklyNet:0,
  owned:Object.freeze([]),
  equipped:Object.freeze([])
})
function withWeekFieldDefaults(record){
  const next={...record}
  for(const [key,value] of Object.entries(WEEK_FIELD_DEFAULTS))if(next[key]==null)next[key]=Array.isArray(value)?value.slice():value
  return next
}
function validateRecord(record){
  if(!validRecord(record))fail('invalid-record','record is not a supported versioned journey record',{version:record?.version})
}
function rawScores(scores){
  if(!Array.isArray(scores)||scores.length!==4)fail('invalid-scores','scores must contain four raw phase marks')
  return scores.map((score,index)=>{
    if(!Number.isFinite(score)||score<0||score>100)fail('invalid-scores','each raw phase mark must be from 0 to 100',{index,score})
    return score
  })
}
function nonnegativeInteger(value,name){
  if(value==null)return 0
  if(!Number.isInteger(value)||value<0)fail('invalid-reward',name+' must be a nonnegative integer',{[name]:value})
  return value
}
function optionalString(value,name){
  if(value==null)return null
  if(typeof value!=='string'||!value)fail('invalid-reward',name+' must be a nonempty string when present')
  return value
}
function readReward(reward={}){
  if(!reward||typeof reward!=='object')fail('invalid-reward','reward must be an object')
  return {
    coins:nonnegativeInteger(reward.coins,'coins'),
    buttons:nonnegativeInteger(reward.buttons,'buttons'),
    nextDay:optionalString(reward.nextDay,'nextDay'),
    nextScene:optionalString(reward.nextScene,'nextScene'),
    line:reward.line==null?null:typeof reward.line==='string'?reward.line:fail('invalid-reward','line must be a string'),
    next:reward.next==null?null:typeof reward.next==='string'?reward.next:fail('invalid-reward','next must be a string')
  }
}
export function applyJobCommit(record,jobId,scores,reward={}){
  validateRecord(record)
  if(typeof jobId!=='string'||!jobId)fail('invalid-job','jobId must be a nonempty string')
  if(record.settled.includes(jobId))return {record,changed:false,duplicate:true}
  const raw=rawScores(scores),pay=readReward(reward)
  const index=record.jobs.findIndex(job=>job?.id===jobId)
  if(index<0)fail('unknown-job','job is not present in the record',{jobId})
  const job=record.jobs[index]
  const committed={
    ...job,
    state:'returned',
    scores:raw.slice(),
    paid:(Number.isFinite(job.paid)?job.paid:0)+pay.coins
  }
  const jobs=record.jobs.slice()
  jobs[index]=committed
  const next={
    ...record,
    jobs,
    active:record.active===jobId?null:record.active??null,
    scene:pay.nextScene??'returned',
    coins:record.coins+pay.coins,
    buttons:Math.max(0,Math.min(4,record.buttons+pay.buttons)),
    settled:[...record.settled,jobId]
  }
  if(pay.nextDay)next.day=pay.nextDay
  if(pay.line!=null)next.line=pay.line
  if(pay.next!=null)next.next=pay.next
  return {record:next,changed:true,duplicate:false,job:committed,reward:pay}
}
function serialize(record){
  validateRecord(record)
  return JSON.stringify(record)
}
function parseRecord(raw){
  if(raw==null)return {kind:'empty'}
  try{
    const record=JSON.parse(raw)
    if(validRecord(record))return {kind:'valid',record:withWeekFieldDefaults(record)}
    return {kind:record&&typeof record==='object'&&Number.isFinite(record.version)&&record.version>RECORD_VERSION?'newer':'damaged'}
  }catch{return {kind:'damaged'}}
}
export function createJourneySave(storage){
  validStorage(storage)
  // An old save that could not be read or kept aside must survive: then nothing is written over it.
  let loaded=false,blocked=null
  function write(record){
    const text=serialize(record)
    if(!loaded)load()
    if(blocked)return {ok:false,written:false,writeFailed:true,record,error:blocked}
    try{
      storage.setItem(SAVE_KEY,text)
      return {ok:true,written:true,writeFailed:false,record}
    }catch(error){
      return {ok:false,written:false,writeFailed:true,record,error:String(error?.message??error)}
    }
  }
  function quarantine(raw,reason){
    const kept={quarantined:true,quarantineOverwritten:false,quarantineWriteFailed:false,reason}
    try{
      for(let n=1;n<=QUARANTINE_SLOTS;n++){
        const key=n===1?QUARANTINE_KEY:QUARANTINE_KEY+'.'+n
        const existing=storage.getItem(key)
        if(existing===raw)return {...kept,preserved:false,quarantinedAs:key}
        if(existing!=null)continue
        storage.setItem(key,raw)
        return {...kept,preserved:true,quarantinedAs:key}
      }
      blocked='every place to keep a damaged save is taken'
    }catch(error){blocked=String(error?.message??error)}
    return {...kept,quarantined:false,quarantineWriteFailed:true,preserved:false,error:blocked}
  }
  function load(){
    let raw=null
    loaded=true
    blocked=null
    try{raw=storage.getItem(SAVE_KEY)}catch(error){
      blocked=String(error?.message??error)
      return {ok:true,record:createRecord(),fresh:true,readFailed:true,error:String(error?.message??error)}
    }
    const parsed=parseRecord(raw)
    if(parsed.kind==='valid')return {ok:true,record:parsed.record,fresh:false,key:SAVE_KEY}
    if(parsed.kind==='empty')return {ok:true,record:createRecord(),fresh:true,key:SAVE_KEY}
    return {ok:true,record:createRecord(),fresh:true,damaged:parsed.kind==='damaged',newer:parsed.kind==='newer',key:SAVE_KEY,...quarantine(raw,parsed.kind)}
  }
  function commit(record){return write(record)}
  function commitJob(record,jobId,scores,reward={}){
    const applied=applyJobCommit(record,jobId,scores,reward)
    if(!applied.changed)return {...applied,ok:true,written:false,writeFailed:false}
    return {...applied,...write(applied.record)}
  }
  return Object.freeze({key:SAVE_KEY,quarantineKey:QUARANTINE_KEY,load,commit,commitJob})
}
