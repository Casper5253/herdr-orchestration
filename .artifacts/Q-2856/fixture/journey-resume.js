export class JourneyResumeError extends Error{
  constructor(code,message,detail={}){
    super(message)
    this.name='JourneyResumeError'
    this.code=code
    this.detail=detail
  }
}
function fail(code,message,detail={}){throw new JourneyResumeError(code,message,detail)}
function finite(value,name){
  if(!Number.isFinite(value))fail('invalid-fit-state',name+' must be finite',{value})
  return value
}
function normalizeError(value,index){
  if(value==null)return null
  return finite(value,'seatedErrors['+index+']')
}
function normalizePose(pose,index){
  if(pose==null||(Array.isArray(pose)&&pose.length===0))return null
  if(!Array.isArray(pose)||pose.length!==8)fail('invalid-fit-state','poses['+index+'] must contain position, quaternion and settle time')
  return pose.map((value,part)=>finite(value,'poses['+index+']['+part+']'))
}
export function normalizeFitState(state){
  if(!state||typeof state!=='object')fail('invalid-fit-state','fit state must be an object')
  if(state.version!==1)fail('unsupported-fit-state','only fit state version 1 is supported',{version:state.version})
  if(!Number.isInteger(state.total)||state.total<1)fail('invalid-fit-state','total must be a positive integer')
  const total=state.total
  if(!Array.isArray(state.seatedIds))fail('invalid-fit-state','seatedIds must be an array')
  const seatedIds=[...new Set(state.seatedIds.map(id=>{
    if(!Number.isInteger(id)||id<1||id>total)fail('invalid-fit-state','seated shard id is outside the layout',{id})
    return id
  }))].sort((a,b)=>a-b)
  if(!Array.isArray(state.seatedErrors)||state.seatedErrors.length!==total)fail('invalid-fit-state','seatedErrors must have one slot per shard')
  const seatedErrors=state.seatedErrors.map(normalizeError)
  for(const id of seatedIds)if(seatedErrors[id-1]==null)fail('invalid-fit-state','seated shard is missing its error',{id})
  for(let id=1;id<=total;id++)if(!seatedIds.includes(id)&&seatedErrors[id-1]!=null)fail('invalid-fit-state','loose shard cannot carry a seated error',{id})
  if(!Array.isArray(state.poses)||state.poses.length!==total)fail('invalid-fit-state','poses must have one slot per shard')
  const poses=state.poses.map(normalizePose)
  for(let id=1;id<=total;id++)if(!seatedIds.includes(id)&&!poses[id-1])fail('invalid-fit-state','loose shard is missing its pose',{id})
  return {
    version:1,
    layout:typeof state.layout==='string'&&state.layout?state.layout:'bowl',
    total,
    seatedIds,
    seatedErrors,
    poses
  }
}
function validateRecord(record){
  if(!record||typeof record!=='object'||!Array.isArray(record.jobs))fail('invalid-record','record must contain jobs')
}
function jobIndex(record,jobId){
  if(typeof jobId!=='string'||!jobId)fail('invalid-job','jobId must be a nonempty string')
  const index=record.jobs.findIndex(job=>job?.id===jobId)
  if(index<0)fail('unknown-job','job is not present in the record',{jobId})
  return index
}
export function captureFitRelease(record,jobId,fitState){
  validateRecord(record)
  const state=normalizeFitState(fitState)
  const index=jobIndex(record,jobId)
  const job=record.jobs[index]
  const nextJob={
    ...job,
    layout:state.layout,
    poses:state.poses.map(pose=>pose?pose.slice():[]),
    seatedErrors:state.seatedErrors.slice(),
    seatedIds:state.seatedIds.slice(),
    phase:state.seatedIds.length===state.total?'lacquer':'fit'
  }
  const jobs=record.jobs.slice()
  jobs[index]=nextJob
  return {record:{...record,jobs},changed:true,job:nextJob,fitState:state}
}
export function commitFitRelease(save,record,jobId,fitState){
  if(!save||typeof save.commit!=='function')fail('invalid-save','a journey-save adapter is required')
  const applied=captureFitRelease(record,jobId,fitState)
  return {...applied,...save.commit(applied.record)}
}
export function fitStateFromJob(job){
  if(!job||typeof job!=='object'||!Array.isArray(job.poses)||!Array.isArray(job.seatedErrors))return null
  return normalizeFitState({
    version:1,
    layout:job.layout??'bowl',
    total:job.poses.length,
    seatedIds:job.seatedIds??job.seatedErrors.map((error,index)=>error==null?null:index+1).filter(Boolean),
    seatedErrors:job.seatedErrors,
    poses:job.poses
  })
}
export function restoreFitRelease(record,jobId,layout=null){
  validateRecord(record)
  const job=record.jobs[jobIndex(record,jobId)]
  const state=fitStateFromJob(job)
  if(state&&layout&&state.layout!==layout)return null
  return state
}
export function fitMark(seatedErrors){
  if(!Array.isArray(seatedErrors))return null
  const errors=seatedErrors.filter(error=>error!=null)
  if(!errors.length)return null
  return 1-errors.reduce((sum,error)=>sum+error,0)/errors.length
}
export function fitProgress(jobOrState){
  const errors=jobOrState?.seatedErrors
  return {seated:(jobOrState?.seatedIds??errors?.map((error,index)=>error==null?null:index+1).filter(Boolean)??[]).length,mark:fitMark(errors)}
}
