import assert from 'node:assert/strict'
import * as T from 'three'
import {tallVase,PIECE_ROWS} from './vase.js'
import piece from '../../../cloud-reports/Q-2801/pieces/river-plate.js'
import {metal} from './metal.js'

const row={...PIECE_ROWS.vase,...piece.row}
const {bowl,fit,seams}=tallVase({row})
assert.equal(bowl.children.length,7)
assert.equal(fit.outlines.length,7)
const key=p=>p.toArray().map(n=>Math.round(n*1e7)).join(',')
const banks=bowl.children.map((mesh,i)=>{
  const edges=new Map(),vertices=new Map()
  const g=mesh.geometry
  const {position,normal,uv}=g.attributes
  assert.deepEqual(g.groups.map(x=>x.materialIndex),[0,1])
  assert.equal(uv.count,position.count)
  const point=index=>new T.Vector3().fromBufferAttribute(position,index).add(mesh.position)
  let volume=0
  for(let j=0;j<position.count;j+=3){
    const tri=[point(j),point(j+1),point(j+2)]
    const [a,b,c]=tri
    const cross=b.clone().sub(a).cross(c.clone().sub(a))
    assert(cross.length()>1e-10,'collapsed face on '+mesh.name)
    volume+=a.dot(cross)/6
    const n=new T.Vector3()
    for(let k=0;k<3;k++){
      n.add(new T.Vector3().fromBufferAttribute(normal,j+k))
      const from=key(tri[k]),to=key(tri[(k+1)%3])
      const id=from+'>'+to
      assert(!edges.has(id),'repeated directed edge on '+mesh.name)
      edges.set(id,to+'>'+from)
      vertices.set(from,tri[k])
    }
    assert(cross.dot(n)>0,'inverted face '+mesh.name+' '+j)
  }
  assert(volume>0)
  for(const opposite of edges.values())assert(edges.has(opposite),'open edge '+mesh.name)
  const positions=[...vertices.values()]
  const touches=p=>positions.some(v=>v.distanceTo(p)<1e-8)
  for(const p of fit.outlines[i])assert(touches(p))
  return touches
})
const pairs=new Set()
for(const {cuts} of seams.views){
  for(const [pair,face,,,back] of cuts){
    const a=banks[Math.floor(pair/10)-1],b=banks[pair%10-1]
    pairs.add(pair)
    for(const line of [face,back])for(const {p} of seams.lines[line]){
      assert(a(p)&&b(p),'unpaired gold bank '+pair+' '+key(p))
    }
  }
}
assert.equal(pairs.size,12)
assert.equal(fit.label,'River plate')
let zones0
for(const error of [0,1]){
  const zones=await metal(new T.Group(),seams)
  if(error===0)zones0=zones
  assert.equal(zones.length,3)
  for(const z of zones){
    const target=z.fit(Array(7).fill(error))
    assert(target>.075&&target<.925,'held pour could pass')
    assert(z.mesh.geometry.attributes.position.array.every(Number.isFinite))
    assert(z.mesh.geometry.attributes.normal.array.every(Number.isFinite))
    assert(z.cells.every(c=>c.error===error))
    for(const c of z.cells)c.gold=3
    z.paint()
    assert(z.mesh.geometry.attributes.coat.array.every(n=>n===3))
  }
}
const W=1280,H=720,camera=new T.PerspectiveCamera()
camera.position.set(.016,.433,.31)
camera.lookAt(new T.Vector3(0,.042,0))
camera.aspect=W/H
camera.fov=2*Math.atan(.337/Math.min(1,camera.aspect/1.52))*180/Math.PI
camera.zoom=1.74
camera.updateProjectionMatrix()
camera.updateMatrixWorld(true)
const distanceToSegment=(p,a,b)=>{
  const dx=b.x-a.x,dy=b.y-a.y,length=dx*dx+dy*dy||1
  const t=T.MathUtils.clamp(((p.x-a.x)*dx+(p.y-a.y)*dy)/length,0,1)
  return Math.hypot(p.x-a.x-t*dx,p.y-a.y-t*dy)
}
const distanceToGuide=(p,route)=>{
  let nearest=Infinity
  for(let i=0;i+1<route.length;i++)nearest=Math.min(nearest,distanceToSegment(p,route[i],route[i+1]))
  return nearest===Infinity?p.distanceTo(route[0]):nearest
}
for(const z of zones0){
  const pose=new T.Quaternion().setFromEuler(new T.Euler(-1.21,-T.MathUtils.degToRad(z.yaw),0))
  const guides=z.routes.map(({route})=>route.map(({p})=>{
    const clip=p.clone().applyQuaternion(pose).project(camera)
    return new T.Vector2((clip.x+1)*W/2,(1-clip.y)*H/2)
  }))
  for(let i=0;i<guides.length;i++)for(let j=i+1;j<guides.length;j++){
    const A=guides[i],B=guides[j]
    const joints=[]
    for(const end of [A[0],A.at(-1)])for(const other of [B[0],B.at(-1)])
      if(end.distanceTo(other)<8)joints.push(end)
    let length=0,close=0
    for(let k=0;k+1<A.length;k++){
      const a=A[k],b=A[k+1],part=a.distanceTo(b),mid=a.clone().add(b).multiplyScalar(.5)
      if(joints.some(joint=>joint.distanceTo(mid)<24))continue
      length+=part
      if(distanceToGuide(mid,B)<24)close+=part
    }
    assert(close<=.1*length,`guides ${i+1}/${j+1} overlap in view yaw ${z.yaw}`)
  }
}
console.log('River plate: 7 closed solids, 12 two-sided gold joints, 3 views, clear guides, bounded pour targets')

