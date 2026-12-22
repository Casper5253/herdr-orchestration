import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {mkdirSync,writeFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {setTimeout as sleep} from 'node:timers/promises'
const [batch,first,last,mode='normal']=process.argv.slice(2)
const dir=resolve(mode==='reopen'?batch:'proof/'+batch+'-'+Date.now()).replaceAll('\\','/')
mkdirSync(dir,{recursive:true})
console.log(dir)
const edge=spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',[
  '--headless=new','--no-first-run','--disable-background-networking','--no-default-browser-check',
  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--disable-extensions','--disable-sync','--disable-component-update','--user-data-dir='+dir+'/profile',
  '--remote-debugging-pipe','about:blank'
],{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true})

let sessionId,id=0,buffer=''
const pending=new Map(),errors=[]
edge.stdio[4].setEncoding('utf8').on('data',chunk=>{
  const messages=(buffer+chunk).split('\0')
  buffer=messages.pop()
  for(const raw of messages){
    const m=JSON.parse(raw)
    if(m.method==='Runtime.exceptionThrown'||m.params?.type==='error')errors.push(m)
    if(m.id)pending.get(m.id)?.(m)
  }
})
async function call(method,params={}){
  const key=++id
  let timer
  try{
    const reply=new Promise((ok,fail)=>{
      pending.set(key,ok)
      timer=setTimeout(()=>fail(Error('Timeout '+method)),20000)
    })
    edge.stdio[3].write(JSON.stringify({id:key,method,params,sessionId})+'\0')
    const m=await reply
    if(m.error)throw Error(JSON.stringify(m.error))
    return m.result
  }finally{clearTimeout(timer);pending.delete(key)}
}
async function evaluate(expression){
  const r=await call('Runtime.evaluate',{expression,returnByValue:true})
  if(r.exceptionDetails)throw Error(r.result.description)
  return r.result.value
}
async function waitFor(read,label,limit=15000){
  const until=Date.now()+limit
  while(Date.now()<until){
    const result=await read()
    if(result)return result
    await sleep(25)
  }
  throw Error('Timed out waiting for '+label)
}

const save=(name,data)=>writeFileSync(dir+'/'+name+'.json',JSON.stringify(data??null,null,2))
async function shot(name){
  const {data}=await call('Page.captureScreenshot',{format:'png'})
  writeFileSync(dir+'/'+name+'.png',Buffer.from(data,'base64'))
}

const val=async expression=>{
 const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true})
 if(r.exceptionDetails)throw Error(r.result.description)
 return r.result.value
}
const resize=async(width,height,deviceScaleFactor=1,mobile=false)=>{
 await call('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor,mobile})
 await sleep(175)
}
async function tap(id,touch=true){
 const [x,y]=await evaluate(`(()=>{let b=document.querySelector('${id}');b.scrollIntoView({block:'nearest'});let r=b.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()`)
 if(touch){
  await call('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y}]})
  await call('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]})
 }else{
  for(const type of ['mousePressed','mouseReleased'])await call('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1})
 }
 await sleep(90)
}
const card=Number(process.argv[6])||0
const url=pathToFileURL(resolve('index.html')).href
async function open(){
 await call('Page.navigate',{url})
 await waitFor(()=>evaluate("document.querySelector('#scene')?.dataset.id"),'load')
 await sleep(100)
}
async function review(){
 const stats=[]
 await evaluate(`window.samples=[];window.realPaint=paint;paint=function(ms){
  realPaint(ms)
  let a=tile(164,150);a.getContext('2d').drawImage(stage,82-X,126-Y)
  samples.push({a,time})
 }`)
 for(let n=+first;n<=+last;n++){
  await evaluate('samples=[];go('+n+')')
  await waitFor(()=>evaluate('!playing'),'end')
  const s=await evaluate(`(()=>{
   const {id,duration,contact,stop}=current
   const series=samples.map(p=>p.time)
   const hit=series.filter(t=>t>=contact&&t<contact+stop)
    const [u,v]=[X-50,Y-current.base]
    const raw=new Uint32Array(petData.data.buffer)
    let mismatches=0,partial=0
    for(let [x,y,color] of art[id].cells){
     if(raw[(v+y)*W+u+x]!==color)mismatches++
     const a=color>>>24
     if(a>0&&a<255)partial++
    }
    return {id,duration,series,hit,mismatches,partial,scale,checks}
  })()`)
  stats.push(s);console.log(s.id,s.series.length,'frames',s.hit.length,'hold',s.mismatches,'wrong')
  assert.equal(s.mismatches,0)
  assert.ok(s.hit.length)
  const rendered=await evaluate(`(()=>{
   const r=current,hit=samples.findIndex(q=>q.time>=r.contact),end=samples.findIndex(q=>q.time>=r.contact+r.stop)
   const pick=t=>samples.reduce((a,b)=>Math.abs(a.time-t)<=Math.abs(b.time-t)?a:b)
   const seq=[.18,.5,.75,.9].map(v=>pick(r.contact*v)).concat(samples[hit],...[.26,.51,.73,1].map(v=>pick(r.contact+r.stop+v*(r.duration-r.contact-r.stop))))
   const contact=samples.slice(Math.max(0,hit-2),end+3)
   const stillFrames=contact.filter(f=>f.time>=r.contact&&f.time<r.contact+r.stop)
   const stamp=stillFrames[0].a.toDataURL()
   if(!stillFrames.every(f=>f.a.toDataURL()===stamp))throw Error('hit stop shimmer '+r.id)
   const band=frames=>{
     let sheet=tile(165*frames.length,168),g=sheet.getContext('2d')
     g.fillStyle='#fffbec';g.fillRect(0,0,sheet.width,sheet.height)
     g.font='10px system-ui'
     frames.forEach(({a,time},i)=>{g.drawImage(a,i*165,0);g.fillStyle=time>=r.contact&&time<r.contact+r.stop?'#ad3309':'#15352b';g.fillText(r.name+'   '+time+' ms',i*165+5,163)})
     return sheet.toDataURL().split(',')[1]
   }
   return [band(seq),band(contact),band([...contact.slice(0,2),stillFrames[0],stillFrames.at(-1),...contact.slice(-3)])]
  })()`)
  for(let i=0;i<3;i++)writeFileSync(dir+'/'+s.id+['-motion','-contact','-edge'][i]+'.png',Buffer.from(rendered[i],'base64'))
  save('motion',stats)
 }
 await evaluate('paint=realPaint;samples=[]')
}
async function ui(){
 await evaluate('go(0)')
 await sleep(882)
 await shot('desktop')
 assert.equal(await evaluate('!!audio'),false)
 await tap('#theatre',false)
 assert.ok(await evaluate('!playing&&time===current.duration'))
 await tap('#sound',false);await tap('#replay',false)
 assert.ok(await evaluate("audio.state==='running'&&playing"))
 await tap('#sound',false);await tap('#theatre',false)
 await call('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:1})
 await resize(390,844,2,true)
 await shot('phone')
 await tap('#replay');await tap('#theatre')
 assert.ok(await evaluate('!playing&&time===current.duration'))
 const phoneFrames=await evaluate(`(()=>{
  const rows=[]
  for(let n=0;n<recipes.length;n++){
   go(n);stop()
   const [u,v]=[X-50,Y-current.base]
   const raw=new Uint32Array(petData.data.buffer)
   let mismatches=0,partial=0
   for(let [x,y,color] of art[current.id].cells){
    if(raw[(v+y)*W+u+x]!==color)mismatches++
    const a=color>>>24
    if(a>0&&a<255)partial++
   }
   rows.push({id:current.id,scale,mismatches,partial})
  }
  go(0);stop()
  return rows
 })()`)
 assert.ok(phoneFrames.every(r=>!r.mismatches));save('phone-poses',phoneFrames)
 await tap('#yes')
 assert.equal(await evaluate('index'),1)
 await tap('#change')
 assert.equal(await evaluate("$('save').disabled"),true)
 await call('Input.insertText',{text:'Two steps, then a smaller hop.'})
 await shot('note')
 await tap('#save')
 assert.equal(await evaluate('index'),2)
 await tap('#skip')
 assert.equal(await evaluate('index'),3)
 await tap('#still')
 await call('Page.navigate',{url:'about:blank'});await sleep(300);await open()
 assert.ok(await evaluate("index===3&&still&&!playing&&decision(recipes[0])==='yes'&&decision(recipes[2])==='skip'&&data.answers[recipes[1].id].note.startsWith('Two')"))
 await tap('#list');await shot('answers')
 await evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>{window.copiedText=t}},configurable:true})")
 await tap('#share')
 assert.ok(await evaluate("copiedText.includes('Two steps')&&copiedText.includes('Skipped')&&copiedText.includes(recipes[0].name+' — Yes')"))
 await evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText:async()=>{throw Error('refused')}},configurable:true})")
 await tap('#share')
 let copied=await evaluate("$('manual').open?$('plain').value:$('outcome').textContent")
 assert.ok(copied.includes('Two steps')&&copied.includes('Skipped'))
 if(await evaluate("$('manual').open"))await tap('#dismiss')
 await tap('#entries button:nth-child(3)')
 await tap('#yes')
 assert.ok(await evaluate("decision(recipes[2])==='yes'"))
 for(const [w,h,d] of [[320,640,2],[360,780,3],[412,915,2.625],[768,1024,2],[1280,720,1.25]]){
  await resize(w,h,d,w<=768)
  const info=await evaluate('({w:innerWidth,sw:document.documentElement.scrollWidth,bottom:document.querySelector(".actions").getBoundingClientRect().bottom,checks})')
  console.log(w,h,info);assert.ok(info.sw<=info.w)
  if(w===320||w===1280)await shot('width-'+w)
 }
 await resize(390,844,2,true)
 await evaluate(`for(let j=0;j<recipes.length;j++){if(!decision(recipes[j])){$('book').close();go(j);choose('yes')}}`)
 assert.ok(await evaluate("$('book').open && $('meter').value===recipes.length"))
 await shot('complete')
 if(card){
   const storeTest=await evaluate("({key,events:historyOfWrites,first:recipes[0].id})")
   assert.ok(storeTest.key.endsWith('flamkit-family'))
   assert.ok(storeTest.events.length&&storeTest.events.every(e=>e.service==='db'&&e.path==='answers/flamkit-family'))
   assert.equal(storeTest.events.at(-1).answers[storeTest.first].choice,'yes')
   save('test-db',storeTest)
 }
 await evaluate("$('book').close();data.still=false;persist()")
 await call('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]})
 await open()
 assert.ok(await evaluate('still&&!playing&&time===current.duration'))
 save('ui',{url,copied,checks:await evaluate('checks'),reduced:true,storage:true})
}
try{
 const {targetInfos}=await call('Target.getTargets')
 sessionId=(await call('Target.attachToTarget',{targetId:targetInfos.find(t=>t.type==='page').targetId,flatten:true})).sessionId
 await call('Page.enable');await call('Runtime.enable')
 if(card)await call('Page.addScriptToEvaluateOnNewDocument',{source:`
  window.historyOfWrites=[]
  window.claude={use:async service=>({doc:path=>({
   get:async()=>({exists:false}),
   set:async v=>{window.historyOfWrites.push({service,path,answers:v.answers})}
  })})}
 `})
 await resize(1280,820)
 await open()
 if(mode==='reopen'){
  assert.ok(await evaluate("recipes.every(r=>decision(r))&&data.answers[recipes[1].id].note==='Two steps, then a smaller hop.'&&audio===null"))
  await tap('#list',false);await shot('reopened')
  console.log('Same profile after closing Edge',await evaluate('total()'))
 }else{
  if(mode!=='ui')await review()
  if(mode!=='review')await ui()
 }
 assert.equal(errors.length,0);console.log('PASS')
}catch(e){
 console.log(e);console.log(await evaluate("document.body.innerText.slice(0,350)").catch(()=>null))
 await shot('error').catch(()=>{});process.exitCode=1
}finally{
 save('errors',errors)
 sessionId=undefined
 await call('Browser.close')
}