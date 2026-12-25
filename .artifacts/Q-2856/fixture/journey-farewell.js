import {PHASES} from './journey-day.js'

// Marks are raw points out of 100. Ignore small changes before picking a phase.
export const IMPROVEMENT_POINTS=5
// Converting fractions to points can leave a five-point gain just below five.
const ROUND_OFF=100*Number.EPSILON

function sameFit(a,b){
  return a?.radius>0&&a.tolerance>0&&a.radius===b?.radius&&a.tolerance===b.tolerance
}

function hasMarks(job){
  return Array.isArray(job?.scores)&&job.scores.length===PHASES.length&&job.scores.every(mark=>Number.isFinite(mark)&&mark>=0&&mark<=100)
}

// Older saves know the piece ID but have no model or fit settings.
export function farewellOutcome({jobs,settled},jobId,pieces=[]){
  const byId=new Map(jobs.filter(Boolean).map(job=>[job.id,job]))
  const model=job=>job.model??pieces.find(piece=>piece.id===job.piece)?.model??job.piece
  const today=byId.get(jobId)
  if(!hasMarks(today))return 'first'
  let previous
  for(let i=settled.indexOf(jobId)-1;i>=0;i--){
    const job=byId.get(settled[i])
    if(!hasMarks(job))continue
    if(model(job)===model(today)){
      previous=job
      break
    }
    if(job.visitor===today.visitor)previous??=job
  }
  if(!previous)return 'first'
  let outcome='flat',best=0
  for(const [index,phase] of PHASES.entries()){
    if(phase==='fit'&&!sameFit(today.fitAllowance,previous.fitAllowance))continue
    const gain=today.scores[index]-previous.scores[index]
    if(gain>=IMPROVEMENT_POINTS-ROUND_OFF&&gain>best+ROUND_OFF){
      best=gain
      outcome=phase
    }
  }
  return outcome
}
