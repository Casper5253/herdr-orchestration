import {FBXLoader} from 'three/addons/loaders/FBXLoader.js'
import {Vector3 as V} from 'three'
import fs from 'node:fs'
const model=new FBXLoader().parse(fs.readFileSync('public/Bowl_Shards.fbx').buffer,'')
const edges=new Map(),points=new Map()
for(const mesh of model.children){
  mesh.updateMatrixWorld()
  const geo=mesh.geometry.applyMatrix4(mesh.matrixWorld)
  const {position,normal,uv}=geo.attributes
  function point(i){
    const v=new V().fromBufferAttribute(position,i)
    v.y-=.0376
    const k=v.toArray().map(x=>Math.round(x*1e6)).join(',')
    if(!points.has(k))points.set(k,{v,n:new V().fromBufferAttribute(normal,i),u:uv.getY(i),adj:new Set()})
    return k
  }
  for(const {start,count,materialIndex} of geo.groups){
    if(materialIndex!==0)continue
    for(let i=start;i<start+count;i+=3){
      const keys=[point(i),point(i+1),point(i+2)]
      for(let j=0;j<3;j++){
        const a=keys[j],b=keys[(j+1)%3]
        if(a===b)continue
        const id=[a,b].sort().join(':')
        if(!edges.has(id))edges.set(id,{a,b,owners:new Set(),count:0})
        const e=edges.get(id);e.count++;e.owners.add(mesh.name)
      }
    }
  }
}
let length=0,open=0
for(const {a,b,owners,count} of edges.values()){
  const p=points.get(a),q=points.get(b)
  if(count===1)open+=p.v.distanceTo(q.v)
  if(count!==1)continue
  length+=p.v.distanceTo(q.v)
  p.adj.add(q)
  q.adj.add(p)
}
console.log({open,length})
const paths=[]
for(const p of [...points.values()].sort((a,b)=>(a.adj.size===2)-(b.adj.size===2))){
 while(p.adj.size){
  const path=[p]
  let v=p
  do{
    const next=[...v.adj][0]
    path.push(next)
    v.adj.delete(next)
    next.adj.delete(v)
    v=next
  }while(v.adj.size===1)
  paths.push(path)
 }
}
console.log(paths.length,paths.map(p=>p.length).sort((a,b)=>b-a).slice(0,32))
// Pair the two banks of each cut. The clay foot has an unpaired edge.
const strips=[]
for(let i=0;i<paths.length;i++){
 let line=[],last=-1
 function flush(){
   if(line.length>1){
     const length=line.slice(1).reduce((s,p,k)=>s+p.v.distanceTo(line[k].v),0)
     if(length>.0006)strips.push(line)
   }
   line=[]
 }
 for(const {v,n,u} of paths[i]){
   let best=.0031,bank=-1,other
   for(let j=0;j<paths.length;j++){
    if(j===i)continue
    const path=paths[j]
    for(let k=1;k<path.length;k++){
      const a=path[k-1],b=path[k]
      if(a.v.distanceToSquared(v)>.00006||a.n.dot(n)<.32)continue
      const delta=b.v.clone().sub(a.v)
      const t=Math.max(0,Math.min(1,delta.dot(v.clone().sub(a.v))/delta.lengthSq()))
      const q=a.v.clone().lerp(b.v,t)
      const d=q.distanceTo(v)
      if(d<best){bank=j;best=d;other=q}
    }
   }
   if(bank!==last)flush()
   last=bank
   if(bank>i&&Math.abs(u-.185)>.00001)line.push({v:v.clone().lerp(other,.5),n,w:best})
 }
 flush()
}
strips.sort((a,b)=>b.length-a.length)
console.log(strips.length)
const output=strips.map(path=>path.map(({v,n,w})=>[...v.toArray(),...n.toArray(),w].map(x=>+x.toFixed(7))))
console.log(output.slice(0,18).map(p=>[p.length,p[Math.floor(p.length/2)].slice(0,3),p[0].slice(0,3),p.at(-1).slice(0,3)]))
fs.writeFileSync('public/joins.json',JSON.stringify(output))
