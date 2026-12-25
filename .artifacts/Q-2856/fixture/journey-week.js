import {meanFour,settleShopSaturday} from './journey-shelf.js'

export const TOOLS=Object.freeze([
  Object.freeze({id:'lamp',cost:44,knob:'opacity',value:.9}),
  Object.freeze({id:'brush',cost:60,knob:'startPx',value:16}),
  Object.freeze({id:'spout',cost:76,knob:'pourMs',value:2800}),
  Object.freeze({id:'puff',cost:94,knob:'perfectPx',value:5.5})
])

export class JourneyWeekError extends Error{
  constructor(code,message,detail={}){
    super(message)
    this.name='JourneyWeekError'
    this.code=code
    this.detail=detail
  }
}
function fail(code,message,detail={}){throw new JourneyWeekError(code,message,detail)}
function nonnegativeInteger(value,name){
  if(value==null)return 0
  if(!Number.isInteger(value)||value<0)fail('invalid-record',name+' must be a nonnegative integer',{[name]:value})
  return value
}
function idList(value,name){
  if(value==null)return []
  if(!Array.isArray(value)||value.some(id=>typeof id!=='string'||!id))fail('invalid-record',name+' must be an array of nonempty ids')
  return value
}
function shelfNumber(value){
  const shelf=value==null?1:value
  if(!Number.isInteger(shelf)||shelf<1||shelf>5)fail('invalid-record','shelf must be an integer from 1 to 5',{shelf:value})
  return shelf
}
function validateRecord(record){
  if(!record||typeof record!=='object'||!Array.isArray(record.jobs)||!Array.isArray(record.settled))fail('invalid-record','record must contain jobs and settled arrays')
  nonnegativeInteger(record.coins,'coins')
}
function readSaturday(input){
  if(!input||typeof input!=='object')fail('invalid-saturday','saturday input must be an object')
  if(typeof input.id!=='string'||!input.id)fail('invalid-saturday','saturday id must be a nonempty string')
  const jobIds=input.jobIds??[]
  if(!Array.isArray(jobIds)||jobIds.some(id=>typeof id!=='string'||!id))fail('invalid-saturday','jobIds must be an array of nonempty ids')
  if(new Set(jobIds).size!==jobIds.length)fail('invalid-saturday','jobIds cannot contain duplicates')
  return {id:input.id,jobIds,purchase:input.purchase??null}
}
function readTool(id,owned){
  if(id==null)return null
  const tool=TOOLS.find(tool=>tool.id===id)
  if(!tool)fail('unknown-tool','unknown tool: '+String(id),{tool:id})
  if(owned.includes(id))fail('already-owned','tool is already owned',{tool:id})
  return tool
}
function payableJob(job,jobId){
  if(!job||typeof job!=='object')fail('unknown-job','week job is not present in the record',{jobId})
  if(job.state!=='returned'&&job.state!=='finished')fail('unfinished-week-job','only finished or returned jobs can be paid',{jobId,state:job.state})
  return job
}
function creditState(job,jobId){
  if(job.credit==null)return null
  if(job.credit!=='pending'&&job.credit!=='credited')fail('invalid-credit','job credit must be pending or credited',{jobId,credit:job.credit})
  return job.credit
}
export function jobPay(job,fallbackTier=1){
  if(!job||typeof job!=='object')fail('invalid-week-job','week job must be an object')
  const mark=meanFour(job.scores,'job.scores')
  const trial=job.kind==='trial'||job.origin==='trial'
  if(trial)return 8+(mark>=85?4:mark>=65?2:0)
  const tier=job.tier??fallbackTier
  if(!Number.isInteger(tier)||tier<1||tier>5)fail('invalid-week-job','shop job tier must be an integer from 1 to 5',{job:job.id,tier})
  return 7+tier+(mark>=85?4:mark>=65?2:0)
}
export function applySaturdaySettlement(record,input){
  validateRecord(record)
  const saturday=readSaturday(input)
  if(record.settled.includes(saturday.id))return {record,changed:false,duplicate:true,payout:0,payments:[],purchase:null,shelf:null}
  const shelf=shelfNumber(record.shelf),weeksHere=nonnegativeInteger(record.weeksHere,'weeksHere')
  const coins=nonnegativeInteger(record.coins,'coins'),due=nonnegativeInteger(record.due,'due')
  const owned=idList(record.owned,'owned'),equipped=idList(record.equipped,'equipped')
  const jobs=record.jobs.slice(),weekJobs=[],entries=[]
  for(const jobId of saturday.jobIds){
    const index=record.jobs.findIndex(job=>job?.id===jobId)
    const job=payableJob(index<0?null:record.jobs[index],jobId)
    weekJobs.push(job)
    entries.push({id:jobId,index,job,amount:nonnegativeInteger(job.paid,'paid'),credit:creditState(job,jobId)})
  }
  const explicitPending=entries.filter(entry=>entry.credit==='pending').reduce((sum,entry)=>sum+entry.amount,0)
  const missing=entries.filter(entry=>entry.credit===null)
  const missingTotal=missing.reduce((sum,entry)=>sum+entry.amount,0)
  let missingCredit='credited'
  if(missingTotal>0&&explicitPending===0){
    if(due===missingTotal)missingCredit='pending'
    else if(due!==0)fail('inconsistent-credit','pending credit cannot be represented from job paid amounts and due',{due,paid:missingTotal})
  }
  let payout=0
  const payments=entries.map(entry=>{
    const credit=entry.credit??missingCredit
    const paidNow=credit==='pending'?entry.amount:0
    payout+=paidNow
    if(entry.job.credit!=='credited')jobs[entry.index]={...entry.job,credit:'credited'}
    return {id:entry.id,amount:entry.amount,credit,paidNow}
  })
  const tool=readTool(saturday.purchase,owned)
  const available=coins+payout,cost=tool?.cost??0
  if(tool&&available<cost)fail('too-little-money','not enough coins for purchase',{tool:tool.id,cost,coins:available})
  const shelfMove=settleShopSaturday({shelf,weeksHere},weekJobs)
  const next={
    ...record,
    jobs,
    coins:available-cost,
    due:Math.max(0,due-payout),
    shelf:shelfMove.shelf,
    weeksHere:shelfMove.weeksHere,
    qualifying:shelfMove.qualifying,
    owned:tool?[...owned,tool.id]:owned,
    equipped:tool&&!equipped.includes(tool.id)?[...equipped,tool.id]:equipped,
    settled:[...record.settled,saturday.id]
  }
  return {
    record:next,changed:true,duplicate:false,payout,payments,
    purchase:tool?{tool:tool.id,cost}:null,
    shelf:shelfMove.result
  }
}
export function commitSaturdaySettlement(save,record,input){
  if(!save||typeof save.commit!=='function')fail('invalid-save','a journey-save adapter is required')
  const applied=applySaturdaySettlement(record,input)
  if(!applied.changed)return {...applied,ok:true,written:false,writeFailed:false}
  return {...applied,...save.commit(applied.record)}
}
