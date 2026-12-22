import {readFileSync as read,existsSync} from "node:fs"
import {inflateSync} from 'node:zlib'
const json=n=>JSON.parse(read(n+'.json'))
function rgb(name){
 const data=read(name),w=data.readUInt32BE(16),h=data.readUInt32BE(20)
 const channels={2:3,6:4}[data[25]]
 if(!channels||data[24]!==8||data[28])throw Error('PNG')
 const idat=[]
 for(let i=8;i<data.length;){
  const n=data.readUInt32BE(i)
  if(data.toString('ascii',i+4,i+8)==='IDAT')idat.push(data.subarray(i+8,i+8+n))
  i+=n+12
 }
 const raw=inflateSync(Buffer.concat(idat)),stride=w*channels
 let p=0
 const out=Buffer.alloc(stride*h)
 for(let y=0;y<h;y++){
  const mode=raw[p++]
  for(let i=y*stride;i<(y+1)*stride;i++){
   const a=i%stride>=channels?out[i-channels]:0,b=y?out[i-stride]:0,c=y&&i%stride>=channels?out[i-stride-channels]:0
   const pa=Math.abs(b-c),pb=Math.abs(a-c),pc=Math.abs(a+b-2*c)
   const f=mode===0?0:mode===1?a:mode===2?b:mode===3?(a+b)>>1:pa<=pb&&pa<=pc?a:pb<=pc?b:c
   out[i]=raw[p++]+f
  }
 }
 return {out,w,h,channels}
}

import {writeFileSync as write} from 'node:fs'
import {createHash} from 'node:crypto'
import motion from './motion.js'
const arts='C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/'
const readText=f=>read('src/'+f,'utf8')
const all=JSON.parse(readText('lines.json')),pictures={},proof=[]
for(const r of all){
 const file=arts+r.age+'/'+r.form+'.png',data=read(file)
 const hash=createHash('sha256').update(data).digest('hex')
 const meta=JSON.parse(read(arts+r.age+'/'+r.form+'.json'))
 r.approval=meta.approval
 if(hash!==meta.native.sha256)throw Error('art mismatch '+r.id)
 const {out,w,h,channels}=rgb(file)
 if(w!==100||h!==100||channels!==4)throw Error('wrong size')
 const raw=new Uint32Array(out.buffer,out.byteOffset,10000)
 let count=0,last=0
 for(let i=0;i<raw.length;i++){
   if(!(raw[i]>>>24)){raw[i]=0;continue}
   count++;last=i
 }
 r.count=count;r.base=1+Math.floor(last/100);r.sha256=hash
 pictures[r.id]='data:image/png;base64,'+data.toString('base64')
 r.duration=r.path.at(-1)[0]
 const art=motion.prepare(r,raw),buf=new Uint32Array(220*156),seen=new Set()
 let prior='',min=99999,hold
 if(!r.path.every((p,i)=>p.slice(0,6).every(Number.isInteger)&&(!i||p[0]>r.path[i-1][0])))throw Error('path '+r.id)
 for(let t=0;t<=r.duration;t++){
   const p=motion.sample(r,t),key=[p.x,p.y,p.open,p.dx,p.dy].join()
   if(t===r.contact)hold=key
   if(t>=r.contact&&t<=r.contact+r.stop&&key!==hold)throw Error('unstable hold '+r.id)
   if(key===prior&&t!==r.duration&&t!==r.contact)continue
   const n=motion.renderPet(r,art,p,buf,220,156,110,132)
   if(t>=r.contact&&t<=r.contact+r.stop)min=Math.min(n,min)
   seen.add(key);prior=key
 }
 if(!hold||min!==count)throw Error('missing contact pixels '+r.id+' '+min+'/'+count)
 if(r.duration>2500)throw Error('too long '+r.id)
 proof.push({id:r.id,approval:r.approval,hash,ms:r.duration,poses:seen.size,contact:r.contact,hold:r.stop,contactPixels:min,sourcePixels:count})
}
if(new Set(all.map(r=>r.id)).size!==all.length)throw Error('duplicate pet')
write('recipes.json',JSON.stringify(all,null,2))
write('proof/pixels.json',JSON.stringify(proof,null,2))
console.log('Verified',proof.length,'pets,',proof.reduce((v,r)=>v+r.poses,0),'distinct transforms')
const approved=json('../Q-2492/card2/recipes')[0]
for(const key of Object.keys(approved))if(!['id','name'].includes(key)&&JSON.stringify(approved[key])!==JSON.stringify(all[0][key]))throw Error('base '+key)
if(all.length!==18||new Set(all.map(r=>JSON.stringify(r.path))).size!==18)throw Error('coverage')
const base=read('../Q-2492/card5/index.html','utf8')
const data='const recipes='+JSON.stringify(all)+', images='+JSON.stringify(pictures)+';'
const ui=base.indexOf('const $=q=>document.getElementById')
const html=(base.slice(0,base.indexOf('const recipes='))+data+'\n'+readText('motion.js')+'\n'+readText('stage.js')+'\n'+base.slice(ui))
.replaceAll('batch-5','flamkit-family')
.replace('The first <em>hello</em>','Flamkit <em>& family</em>')
.replace('<b>What I need from you:</b> watch each pet arrive, then choose Yes, Change or Skip. Nothing goes into the game without your Yes.', 'Six looks, three ages each. Watch the fire grow up. Choose Yes, Change or Skip for each arrival.')
.replace('</style>', '#pet,#editTitle{font-size:clamp(21px,5.6vw,34px)}#entries button{white-space:normal;overflow-wrap:anywhere} #entries button b{min-width:0}</style>')
if(!html.includes('answers/flamkit-family')||!html.includes('v1.flamkit-family'))throw Error('keys')
write('index.html',html)
