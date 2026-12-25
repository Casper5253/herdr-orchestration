const panel=document.querySelector('aside')
const [amount,title,fill,action,detail]=panel.querySelectorAll('strong,output,i,b,small')
const mark=document.querySelector('#mark')
const tips=document.querySelector('#tips')
const verbNode=document.querySelector('#verb')
const scores=document.querySelector('#scores')
const scoreGrade=document.querySelector('#score-grade')
const scoreCells={
  fit:document.querySelector('#score-fit'),
  lacquer:document.querySelector('#score-lacquer'),
  fill:document.querySelector('#score-fill'),
  gold:document.querySelector('#score-gold')
}
const scoreBest=document.querySelector('#score-best')
const liveNode=document.querySelector('#live')
const gapsNav=document.querySelector('#gaps')
const helpButton=document.querySelector('#help-toggle')
const set=(node,text)=>{if(node&&node.textContent!==text)node.textContent=text}
export const percent=n=>Math.round(n*100)+'%'

let liveShown='',livePending='',liveAt=0,liveTimer=null
function flushLive(){
  liveTimer=null
  if(!livePending||livePending===liveShown)return
  liveShown=livePending
  liveAt=performance.now()
  if(liveNode)liveNode.textContent=liveShown
}
function queueLive(name,verb,note){
  const text=name+'. '+verb+(note?'. '+note:'')
  if(text===liveShown){livePending=text;return}
  livePending=text
  const wait=Math.max(0,600-(performance.now()-liveAt))
  if(wait>0){liveTimer??=setTimeout(flushLive,wait);return}
  flushLive()
}

export function meter(name,value,verb,note,immediate=false){
  set(title,name)
  set(amount,percent(value))
  fill.style.width=percent(value)
  set(action,verb)
  set(detail,note)
  queueLive(name,verb,note)
  if(immediate){
    if(liveTimer)clearTimeout(liveTimer)
    liveTimer=null
    flushLive()
  }
}
export function pulse(ok){
  panel.className=ok?'hit':'miss'
  clearTimeout(pulse.timer)
  pulse.timer=setTimeout(()=>panel.className='',330)
}
export function ring(point,ok=false,radius=9){
  mark.hidden=!point
  if(!point)return
  mark.style.left=point.x+'px'
  mark.style.top=point.y+'px'
  mark.style.width=mark.style.height=2*radius+'px'
  mark.className=ok?'hit':''
}
const fillTarget=document.querySelector('#fill-target')
const fillRing=document.querySelector('#fill-ring')
export function clearTiming(){
  if(fillTarget)fillTarget.hidden=true
  if(fillRing)fillRing.hidden=true
}
// The shrinking ring and the small stationary line share a centre, so the
// player releases when the two circles meet.
export function timing(point,targetRadius,ringRadius,state){
  if(!fillTarget||!fillRing)return
  const put=(node,radius)=>{
    node.hidden=false
    node.style.left=point.x+'px'
    node.style.top=point.y+'px'
    node.style.width=node.style.height=radius*2+'px'
  }
  put(fillTarget,targetRadius)
  if(ringRadius==null){fillRing.hidden=true;return}
  put(fillRing,ringRadius)
  fillRing.className=state??''
}
export function tip(kind,text,point){
  const node=document.createElement('span')
  node.className='tip '+kind
  node.dataset.kind=kind
  node.textContent=text
  node.style.left=point.x+'px'
  node.style.top=point.y+'px'
  tips.append(node)
  for(const old of [...tips.querySelectorAll('.tip')].slice(0,-3))old.remove()
  requestAnimationFrame(()=>node.classList.add('show'))
  setTimeout(()=>{
    node.classList.remove('show')
    setTimeout(()=>node.remove(),180)
  },1450)
}
export function grade(text,kind,point,avoid){
  const node=document.createElement('span')
  const base='grade '+kind
  node.className=base
  node.dataset.kind=kind
  node.textContent=text
  let dx=0,dy=-1
  if(avoid){
    const ax=point.x-avoid.x,ay=point.y-avoid.y,len=Math.hypot(ax,ay)
    if(len>1){dx=ax/len;dy=ay/len}
  }
  const off=28
  node.style.left=(point.x+dx*off)+'px'
  node.style.top=(point.y+dy*off)+'px'
  tips.append(node)
  for(const old of [...tips.querySelectorAll('.grade')].slice(0,-2))old.remove()
  requestAnimationFrame(()=>{node.className=base+' show'})
  setTimeout(()=>{
    node.className=base
    setTimeout(()=>node.remove(),140)
  },700)
}
export function clearMoment(point){
  const node=document.createElement('span')
  node.className='clear'
  node.style.left=point.x+'px'
  node.style.top=point.y+'px'
  tips.append(node)
  setTimeout(()=>node.remove(),760)
}
export function bloom(point){
  const node=document.createElement('span')
  node.className='bloom'
  node.style.left=point.x+'px'
  node.style.top=point.y+'px'
  tips.append(node)
  setTimeout(()=>node.remove(),820)
}

let verbOn=false,verbText=''
export function showVerb(text,point){
  if(!verbNode)return
  if(verbText!==text){verbText=text;verbNode.textContent=text}
  if(point){verbNode.style.left=point.x+'px';verbNode.style.top=point.y+'px'}
  if(verbOn)return
  verbOn=true
  verbNode.hidden=false
  verbNode.className='verb'
  requestAnimationFrame(()=>{if(verbOn)verbNode.className='verb show'})
}
export function hideVerb(){
  if(!verbNode||!verbOn)return
  verbOn=false
  verbNode.className='verb'
  setTimeout(()=>{if(!verbOn)verbNode.hidden=true},260)
}

export function placeScores(box,w,h,sw=180,sh=130,obstacles=[]){
  const narrow=w/h<.75,margin=12,bottomReserve=64
  const cx=(box.minX+box.maxX)/2,cy=(box.minY+box.maxY)/2
  const clamp=(x,y)=>[
    Math.max(margin,Math.min(x,w-sw-margin)),
    Math.max(margin,Math.min(y,h-bottomReserve-sh))
  ]
  const candidates=[]
  const add=(name,x,y)=>candidates.push({name,x,y})
  if(narrow){
    add('below',cx-sw/2,box.maxY+margin)
    add('above',cx-sw/2,box.minY-sh-margin)
  }else{
    const leftFirst=box.minX>w-box.maxX
    add(leftFirst?'left':'right',leftFirst?box.minX-sw-margin:box.maxX+margin,cy-sh/2)
    add(leftFirst?'right':'left',leftFirst?box.maxX+margin:box.minX-sw-margin,cy-sh/2)
    add('below',cx-sw/2,box.maxY+margin)
    add('above',cx-sw/2,box.minY-sh-margin)
  }
  const separated=(a,b,gap)=>a.maxX+gap<=b.minX||b.maxX+gap<=a.minX||a.maxY+gap<=b.minY||b.maxY+gap<=a.minY
  const overlapArea=(a,b)=>Math.max(0,Math.min(a.maxX,b.maxX)-Math.max(a.minX,b.minX))*Math.max(0,Math.min(a.maxY,b.maxY)-Math.max(a.minY,b.minY))
  let best=null
  for(const c of candidates){
    const [x,y]=clamp(c.x,c.y),sb={minX:x,minY:y,maxX:x+sw,maxY:y+sh}
    const expanded={minX:box.minX-margin,minY:box.minY-margin,maxX:box.maxX+margin,maxY:box.maxY+margin}
    let penalty=overlapArea(sb,expanded)*100
    if(x<margin||y<margin||x+sw>w-margin||y+sh>h-margin)penalty+=1e6
    if(y+sh>h-bottomReserve)penalty+=5e5
    for(const o of obstacles)if(!separated(sb,o,8))penalty+=overlapArea(sb,o)*50+1000
    if(penalty===0)return {x,y,placement:c.name,overlap:false}
    if(!best||penalty<best.penalty)best={x,y,placement:c.name,penalty}
  }
  return {...best,overlap:true}
}
const SCORE_REST=700
let scoreSpot=null
export function showScores(point,data){
  if(!scores)return
  scores.hidden=false
  set(scoreGrade,data.grade)
  for(const key of ['fit','lacquer','fill','gold'])set(scoreCells[key],percent(data.values[key]))
  set(scoreBest,data.best)
  const rect=scores.getBoundingClientRect?.()??{width:180,height:130}
  const obstacles=[]
  for(const node of [helpButton,document.querySelector('#next-piece')]){
    if(!node||node.hidden)continue
    const r=node.getBoundingClientRect?.()
    if(r?.width&&r?.height)obstacles.push({minX:r.left,minY:r.top,maxX:r.right,maxY:r.bottom})
  }
  const sw=Math.max(180,rect.width),sh=Math.max(120,rect.height)
  const live=point.box??{minX:point.x,minY:point.y,maxX:point.x,maxY:point.y}
  const key=[innerWidth,innerHeight,Math.round(sw),Math.round(sh),obstacles.length].join()
  // Home is where the whole turn leaves room. Step aside only when the piece rests in the text, not
  // while the camera is still moving, and go home again once that spot is clear.
  const touches=p=>p.x<live.maxX+8&&p.x+sw>live.minX-8&&p.y<live.maxY+8&&p.y+sh>live.minY-8
  const place=box=>placeScores(box,innerWidth,innerHeight,sw,sh,obstacles)
  if(scoreSpot?.key!==key){
    const still=place(point.sweep??live),home=still.overlap?place(live):still
    scoreSpot={key,home,away:null,since:null}
  }
  const now=performance.now(),spot=scoreSpot
  const homeFree=!touches(spot.home)
  if(spot.away?!homeFree&&!touches(spot.away):homeFree)spot.since=null
  else if((spot.since??=now)<=now-SCORE_REST){
    spot.away=homeFree?null:place(live)
    spot.since=null
  }
  const placed=spot.away??spot.home
  scores.dataset.placement=placed.placement
  scores.dataset.overlap=String(!!placed.overlap)
  scores.style.left=placed.x+'px'
  scores.style.top=placed.y+'px'
}
export function hideScores(){
  scoreSpot=null
  if(scores&&!scores.hidden)scores.hidden=true
}

function toggleHelp(){
  if(!panel)return
  const open=!!panel.hidden
  panel.hidden=!open
  if(gapsNav)gapsNav.hidden=!open
  helpButton?.setAttribute?.('aria-expanded',String(open))
}
helpButton?.addEventListener?.('click',toggleHelp)
if(typeof window!=='undefined'&&window.addEventListener)
  window.addEventListener('keydown',e=>{
    if(e.code==='KeyH'&&!e.repeat)toggleHelp()
  })
