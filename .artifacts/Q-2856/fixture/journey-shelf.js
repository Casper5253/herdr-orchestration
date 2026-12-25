// Pure journey shelf rules. No rendering, storage, integration or side effects.

export const shelves=Object.freeze([
  Object.freeze({shelf:1,name:'easy',example:'saucer',fit:Object.freeze({shards:9,mm:2.7,degrees:4}),lacquerLines:4,fillZones:4,goldTaps:16}),
  Object.freeze({shelf:2,name:'normal',example:'bowl',fit:Object.freeze({shards:7,mm:2.7,degrees:4}),lacquerLines:6,fillZones:5,goldTaps:25}),
  Object.freeze({shelf:3,name:'tall vase',example:'tall vase',fit:Object.freeze({shards:7,mm:2.3,degrees:3.2}),lacquerLines:3,fillZones:3,goldTaps:21}),
  Object.freeze({shelf:4,name:'saucer',example:'saucer',fit:Object.freeze({shards:9,mm:1.9,degrees:2.5}),lacquerLines:4,fillZones:4,goldTaps:16}),
  Object.freeze({shelf:5,name:'stretch',example:'plum',fit:Object.freeze({shards:9,mm:1.9,degrees:2.5}),lacquerLines:8,fillZones:4,goldTaps:24})
])

export const trialThresholds=Object.freeze({shelf2:65,shelf3:75,maxShelf:3})
export const shopPromotionMarks=Object.freeze({1:65,2:75,3:85,4:92})

function number(value,name){
  if(!Number.isFinite(value))throw TypeError(name+' must be a finite number')
  return value
}
function mark(value,name){
  const n=number(value,name)
  if(n<0||n>100)throw RangeError(name+' must be from 0 to 100')
  return n
}
function mean(values,name){
  if(!Array.isArray(values)||values.length!==4)throw TypeError(name+' must contain four raw phase marks')
  return values.reduce((sum,value,index)=>sum+mark(value,`${name}[${index}]`),0)/4
}
export function meanFour(scores,name='scores'){
  return mean(scores,name)
}
export function medianThree(values,name='marks'){
  if(!Array.isArray(values)||values.length!==3)throw TypeError(name+' must contain three marks')
  return values.map((value,index)=>mark(value,`${name}[${index}]`)).sort((a,b)=>a-b)[1]
}
export function exactJobMark(job,name='job'){
  if(!job||typeof job!=='object')throw TypeError(name+' must be a job result')
  return mean(job.scores,`${name}.scores`)
}
function trialShelf(mark){
  return mark<trialThresholds.shelf2?1:mark<trialThresholds.shelf3?2:trialThresholds.maxShelf
}
export function resolveTrialShelf(results){
  if(!Array.isArray(results)||results.length!==3)throw TypeError('trial results must contain exactly three jobs')
  const firstMarks=results.slice(0,2).map((job,index)=>exactJobMark(job,`trial[${index}]`))
  const stretch=results[2]
  const parked=stretch.state==='parked'
  if(!parked&&stretch.state!=='finished')throw TypeError('the stretch trial must be finished or parked')
  const stretchMark=parked?null:exactJobMark(stretch,'trial[2]')
  const marks=[...firstMarks,stretchMark]
  const decidingMark=parked?Math.min(firstMarks[0],firstMarks[1]):medianThree(marks,'trial marks')
  return Object.freeze({
    shelf:trialShelf(decidingMark),
    decidingMark,
    displayMark:Math.round(decidingMark),
    jobMarks:Object.freeze(marks.slice()),
    basis:parked?'lower of first two because stretch is parked':'median of three finished trials',
    progress:parked?stretch.progress??null:null,
    cappedAt:trialThresholds.maxShelf
  })
}
function jobScore(job,index){
  if(Number.isFinite(job?.score))return mark(job.score,`jobs[${index}].score`)
  return exactJobMark(job,`jobs[${index}]`)
}
export function shopJobQualifies(job,playerShelf,index=0){
  if(!job||typeof job!=='object')return false
  if(job.kind==='trial'||job.origin==='trial')return false
  if(job.state&&job.state!=='finished'&&job.state!=='returned')return false
  const needed=shopPromotionMarks[playerShelf]
  return needed!=null&&job.tier===playerShelf&&jobScore(job,index)>=needed
}
export function settleShopSaturday(player,jobs=[]){
  if(!player||typeof player!=='object')throw TypeError('player is required')
  const shelf=Math.trunc(number(player.shelf,'player.shelf'))
  if(shelf<1||shelf>5)throw RangeError('player.shelf must be from 1 to 5')
  const weeksBefore=Math.max(0,Math.trunc(number(player.weeksHere??0,'player.weeksHere')))
  if(!Array.isArray(jobs))throw TypeError('jobs must be an array')
  const qualifyingJobs=jobs.filter((job,index)=>shopJobQualifies(job,shelf,index))
  const twoQualifyingJobs=qualifyingJobs.length>=2
  const completedSaturdays=weeksBefore+1
  const twoSaturdays=completedSaturdays>=2
  const canMove=shelf<5&&(twoQualifyingJobs||twoSaturdays)
  const nextShelf=canMove?shelf+1:shelf
  return Object.freeze({
    ...player,
    shelf:nextShelf,
    weeksHere:canMove?0:completedSaturdays,
    qualifying:qualifyingJobs.length,
    result:Object.freeze({
      previousShelf:shelf,
      shelf:nextShelf,
      moved:nextShelf>shelf,
      neverDown:nextShelf>=shelf,
      qualifyingJobs:qualifyingJobs.length,
      qualifyingIds:Object.freeze(qualifyingJobs.map(job=>job.id).filter(Boolean)),
      neededMark:shopPromotionMarks[shelf]??null,
      twoQualifyingJobs,
      completedSaturdays,
      twoSaturdays,
      trialJobsIgnored:jobs.filter(job=>job?.kind==='trial'||job?.origin==='trial').length
    })
  })
}
