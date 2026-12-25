import {spawn,spawnSync} from 'node:child_process'
import {createHash} from 'node:crypto'
import {copyFileSync,existsSync,mkdirSync,readFileSync,readdirSync,statSync,writeFileSync} from 'node:fs'
import {freemem,totalmem} from 'node:os'
import {dirname,resolve} from 'node:path'
import {fileURLToPath,pathToFileURL} from 'node:url'
import {setTimeout as sleep} from 'node:timers/promises'
import net from 'node:net'

export const SHELF_IDS=['02','06','08','12','14','17','20','24','25','26','31','34']
const here=dirname(fileURLToPath(import.meta.url))
const wt=resolve(here,'../..')
const sha=buf=>createHash('sha256').update(buf).digest('hex')
const fileSha=path=>sha(readFileSync(path))
export const FRAME_PLAN=[
  ...Array.from({length:72},(_,i)=>({dir:'mended',name:String(i).padStart(2,'0')+'.webp',yaw:i*Math.PI/36,mend:1})),
  ...Array.from({length:72},(_,i)=>({dir:'broken',name:String(i).padStart(2,'0')+'.webp',yaw:i*Math.PI/36,mend:0})),
  ...Array.from({length:16},(_,i)=>({dir:'mending',name:String(i).padStart(2,'0')+'.webp',yaw:0,mend:i/15}))
]
function parsePieces(){
  const a=process.argv.find(x=>x.startsWith('--piece='))
  if(!a)return SHELF_IDS
  const ids=a.slice(8).split(',').filter(Boolean)
  for(const id of ids)if(!SHELF_IDS.includes(id))throw Error('unknown piece '+id)
  return ids
}
function dataBuffer(dataUrl){
  const m=/^data:image\/webp;base64,(.*)$/.exec(dataUrl||'')
  if(!m)throw Error('studio did not return a webp data URL')
  return Buffer.from(m[1],'base64')
}
export async function capturePiece(page,id,outRoot=resolve(wt,'.artifacts/shelf-turns')){
  const root=resolve(outRoot,id)
  for(const d of ['mended','broken','mending'])mkdirSync(resolve(root,d),{recursive:true})
  const captured=[]
  for(const f of FRAME_PLAN){
    const path=resolve(root,f.dir,f.name)
    if(existsSync(path)&&statSync(path).size>0)continue
    const buf=dataBuffer(await page.shot(f.yaw,f.mend))
    if(buf.length>70000)throw Error(id+' '+f.dir+'/'+f.name+' is '+buf.length+' bytes over 70000')
    writeFileSync(path,buf)
    captured.push(f.dir+'/'+f.name)
  }
  const copies=[['broken/00.webp','mending/00.webp'],['mended/00.webp','mending/15.webp']]
  for(const [from,to] of copies){
    const a=resolve(root,from),b=resolve(root,to)
    if(existsSync(a)&&(!existsSync(b)||sha(readFileSync(a))!==sha(readFileSync(b))))copyFileSync(a,b)
  }
  return {id,root,captured}
}
export function writePieceManifest(id,outRoot=resolve(wt,'.artifacts/shelf-turns'),extra={}){
  const root=resolve(outRoot,id),files=[]
  for(const d of ['mended','broken','mending'])for(const name of readdirSync(resolve(root,d)).filter(x=>x.endsWith('.webp')).sort()){
    const p=resolve(root,d,name),buf=readFileSync(p)
    files.push({path:d+'/'+name,bytes:buf.length,sha256:sha(buf)})
  }
  const sourceFiles=['slices/threejs/shelf-studio.html','slices/threejs/shelf-studio.js','slices/threejs/render-shelf-turns.mjs','slices/threejs/shelf.js','slices/threejs/shelf-frame.mjs','slices/threejs/shelf-fracture.mjs','slices/threejs/metal.js','slices/threejs/vase.js','slices/threejs/light.js','slices/threejs/shelf-glaze.mjs','slices/threejs/glaze-web-pool.mjs','slices/threejs/glaze-web-worker.js','slices/threejs/glaze-raster-core.mjs','slices/threejs/glaze-raster.mjs','slices/threejs/patterns.mjs']
  const sources={}
  for(const rel of sourceFiles)sources[rel]=fileSha(resolve(wt,rel))
  const manifest={piece:id,frame:{cssWidth:800,cssHeight:600,pixelRatio:2,imageWidth:800,imageHeight:600},counts:{mended:files.filter(f=>f.path.startsWith('mended/')).length,broken:files.filter(f=>f.path.startsWith('broken/')).length,mending:files.filter(f=>f.path.startsWith('mending/')).length},files,sources,...extra}
  writeFileSync(resolve(root,'manifest.json'),JSON.stringify(manifest,null,2))
  return manifest
}
class Edge{
  constructor(profile){this.profile=profile;this.pending=new Map();this.id=0;this.buffer='';this.sessionId=null;this.proc=null;this.exited=false}
  async launch(){
    const exe='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
    const args=['--headless=new','--no-first-run','--disable-background-networking','--no-default-browser-check','--mute-audio','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--disable-extensions','--disable-sync','--disable-component-update','--user-data-dir='+this.profile,'--remote-debugging-pipe','about:blank']
    this.proc=spawn(exe,args,{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true})
    this.pid=this.proc.pid
    this.proc.once('exit',(code,signal)=>{this.exited=true;this.exit={code,signal}})
    this.proc.stdio[4].setEncoding('utf8').on('data',chunk=>{
      const parts=(this.buffer+chunk).split('\0');this.buffer=parts.pop()
      for(const raw of parts){let m;try{m=JSON.parse(raw)}catch{continue}if(m.id){const f=this.pending.get(m.id);this.pending.delete(m.id);if(f)f(m)}}
    })
    const until=Date.now()+15000
    while(Date.now()<until){
      try{
        const {targetInfos}=await this.call('Target.getTargets')
        const page=targetInfos.find(t=>t.type==='page')
        if(page){this.sessionId=(await this.call('Target.attachToTarget',{targetId:page.targetId,flatten:true})).sessionId;await this.call('Runtime.enable');await this.call('Page.enable');return}
      }catch{}
      await sleep(100)
    }
    throw Error('could not attach to Edge')
  }
  async call(method,params={},timeout=45000){
    const id=++this.id,payload={id,method,params}
    if(this.sessionId)payload.sessionId=this.sessionId
    return await new Promise((ok,fail)=>{
      const timer=setTimeout(()=>{this.pending.delete(id);fail(Error('CDP timeout '+method))},timeout)
      this.pending.set(id,m=>{clearTimeout(timer);m.error?fail(Error(method+': '+JSON.stringify(m.error))):ok(m.result)})
      this.proc.stdio[3].write(JSON.stringify(payload)+'\0')
    })
  }
  async evaluate(expression,timeout=30000){
    const r=await this.call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true},timeout)
    if(r.exceptionDetails)throw Error('page eval: '+JSON.stringify(r.exceptionDetails))
    return r.result?.value
  }
  async open(url){
    await this.call('Page.navigate',{url})
    const until=Date.now()+120000
    while(Date.now()<until){
      try{
        const ready=await this.evaluate('window.studio?window.studio.ready.then(x=>({ok:true,piece:x.piece})):null',30000)
        if(ready?.ok)return ready
      }catch{}
      await sleep(250)
    }
    throw Error('studio ready timeout')
  }
  async shot(yaw,mend){return await this.evaluate(`window.studio.shot(${JSON.stringify(yaw)},${JSON.stringify(mend)})`,30000)}
  async close(){
    if(!this.proc)return
    try{await this.call('Browser.close',{},5000)}catch{}
    const until=Date.now()+5000
    while(!this.exited&&Date.now()<until)await sleep(50)
    if(!this.exited){
      try{this.proc.kill('SIGKILL')}catch{}
      const until2=Date.now()+3000
      while(!this.exited&&Date.now()<until2)await sleep(50)
    }
  }
}
async function ram4(stage){
  for(let i=0;i<20;i++){
    const free=freemem()/2**30
    if(free>=4)return free
    await sleep(5000)
  }
  throw Error('free RAM below 4 GiB before '+stage)
}
function portOpen(port){return new Promise(ok=>{const s=net.connect({host:'127.0.0.1',port});const done=v=>{try{s.destroy()}catch{};ok(v)};s.once('connect',()=>done(true));s.once('error',()=>done(false));setTimeout(()=>done(false),800)})}
async function realMain(){
  if(!process.argv.includes('--slot-granted')||process.env.SHELF_TURN_SLOT_GRANTED!=='1')throw Error('BLOCKED: need --slot-granted and SHELF_TURN_SLOT_GRANTED=1')
  const ids=parsePieces(),port=+(process.env.SHELF_TURN_PORT||5317),outRoot=resolve(wt,'.artifacts/shelf-turns'),runDir=resolve(outRoot,'run-'+new Date().toISOString().replace(/[:.]/g,'-'))
  mkdirSync(runDir,{recursive:true})
  if(await portOpen(port))throw Error('port '+port+' already listening')
  const {createServer}=await import(pathToFileURL(resolve(here,'node_modules/vite/dist/node/index.js')).href)
  const server=await createServer({configFile:false,envFile:false,root:here,cacheDir:resolve(runDir,'vite-cache'),server:{host:'127.0.0.1',port,strictPort:true,hmr:false,watch:null}})
  const results=[],errors=[]
  try{
    await server.listen()
    let cursor=0
    async function worker(slot){
      while(cursor<ids.length){
        const id=ids[cursor++]
        await ram4('page '+id)
        const edge=new Edge(resolve(runDir,'profile-'+id))
        try{
          await edge.launch()
          await edge.open(`http://127.0.0.1:${port}/shelf-studio.html?piece=${id}`)
          results.push(await capturePiece(edge,id,outRoot))
          writePieceManifest(id,outRoot,{capturedAt:new Date().toISOString(),totalGib:+(totalmem()/2**30).toFixed(2)})
        }catch(e){errors.push({id,error:String(e&&e.stack||e)})}
        finally{await edge.close()}
      }
    }
    await Promise.all(Array.from({length:Math.min(2,ids.length)},(_,i)=>worker(i)))
    if(errors.length)throw Error(JSON.stringify(errors))
    writeFileSync(resolve(outRoot,'manifest.json'),JSON.stringify({pieces:ids,counts:Object.fromEntries(ids.map(id=>[id,writePieceManifest(id,outRoot).counts])),completedAt:new Date().toISOString()},null,2))
    const check=spawnSync('python',[resolve(here,'check-shelf-turns.py'),outRoot,ids.join(',')],{encoding:'utf8',timeout:240000})
    writeFileSync(resolve(runDir,'check-stdout.txt'),check.stdout||'')
    writeFileSync(resolve(runDir,'check-stderr.txt'),check.stderr||'')
    if(check.error||check.status!==0)throw Error('shelf-turn validation failed: '+(check.error||check.stderr||check.status))
    const sheetPath=resolve(outRoot,'contact-sheet.webp')
    const sheet=spawnSync('python',[resolve(here,'make-shelf-contact-sheet.py'),outRoot,sheetPath,ids.join(',')],{encoding:'utf8',timeout:120000})
    writeFileSync(resolve(runDir,'contact-stdout.txt'),sheet.stdout||'')
    writeFileSync(resolve(runDir,'contact-stderr.txt'),sheet.stderr||'')
    if(sheet.error||sheet.status!==0||!existsSync(sheetPath))throw Error('contact sheet failed: '+(sheet.error||sheet.stderr||sheet.status))
  }finally{
    try{await server.close()}catch{}
    if(await portOpen(port))throw Error('port '+port+' still listening after close')
  }
  console.log('shelf turns complete',ids.join(','),outRoot)
}
if(import.meta.url===pathToFileURL(process.argv[1]).href)realMain().catch(e=>{console.error('FAILED',e);process.exitCode=1})
