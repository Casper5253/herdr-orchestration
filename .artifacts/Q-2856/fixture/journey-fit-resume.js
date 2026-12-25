import {createJourneySave} from './journey-save.js'
import {commitFitRelease,restoreFitRelease} from './journey-resume.js'

const storage={
  getItem:key=>globalThis.localStorage.getItem(key),
  setItem:(key,value)=>globalThis.localStorage.setItem(key,value)
}
function resumeJob(visit){
  if(visit?.jobId)return {jobId:visit.jobId,offer:visit.day?.offers?.find(offer=>offer.jobId===visit.jobId)}
  if(visit?.hash==='noor')return {jobId:'noor',offer:null}
  return null
}
function activeRecord(record,visit,jobId,offer){
  const jobs=record.jobs.slice()
  const index=jobs.findIndex(job=>job?.id===jobId)
  if(index>=0&&(jobs[index].state!=='active'||!['fit','lacquer'].includes(jobs[index].phase)))return null
  const base=index>=0?jobs[index]:{}
  const job={
    id:jobId,origin:offer?.origin??visit.day?.id??visit.hash,piece:offer?.piece?.id??visit.piece,
    visitor:(offer?.visitor??visit.visitor)?.id??visit.visitor?.id,state:'active',phase:'fit',paid:0,
    tier:offer?.tier??record.shelf??1,...base,state:'active'
  }
  if(index<0)jobs.push(job)
  else jobs[index]=job
  const next={...record,jobs,active:jobId,scene:'fit'}
  if(visit.day)next.day=visit.day.id
  return next
}
export function connectFitResume({visit,mend,story=null,storage:store=storage}){
  const found=resumeJob(visit)
  if(!found||!mend?.onFitRelease)return null
  const {jobId,offer}=found,layout=visit.piece,save=createJourneySave(store)
  const loaded=save.load().record
  const job=loaded.jobs.find(entry=>entry?.id===jobId)
  let saved=null
  if(job?.state==='active'&&['fit','lacquer','fill','gold'].includes(job.phase)){
    // A save that no longer fits the piece means loose shards, never a game that will not open.
    try{
      saved=restoreFitRelease(loaded,jobId,layout)
      if(saved){mend.restoreFitState(saved);story?.resume?.()}
    }catch{saved=null}
  }
  const restored=!!saved
  const detach=mend.onFitRelease(state=>{
    const current=save.load().record
    if(current.settled.includes(jobId))return
    const record=activeRecord(current,visit,jobId,offer)
    if(record)commitFitRelease(save,record,jobId,{...state,layout})
  })
  return {jobId,restored,detach}
}
