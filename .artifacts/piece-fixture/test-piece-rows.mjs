import assert from 'node:assert/strict'
import * as T from 'three'
import {PIECE_ROWS,tallVase} from './vase.js'
for(const [id,row] of Object.entries(PIECE_ROWS).filter(([id])=>!process.env.PIECE_ROW||id===process.env.PIECE_ROW)){
  const {bowl,fit,seams}=tallVase({row:id})
  const n=row.strips+1
  assert.equal(bowl.children.length,n,id+' shards')
  assert.equal(fit.outlines.length,n,id+' outlines')
  assert.equal(fit.label,row.label)
  assert.equal(fit.slots.length,n)
  assert.equal(row.angles.length,n)
  assert.equal(seams.views.length,Math.ceil(row.strips/2))
  assert.equal(seams.reveal.label,'Mend the '+row.noun+' again')
  assert.equal(seams.reveal.href,'?piece='+id)
  const pairs=new Set()
  for(const {cuts} of seams.views)for(const [pair] of cuts)pairs.add(pair)
  assert.equal(pairs.size,row.strips*2,id+' seams')
  for(const mesh of bowl.children){
    const g=mesh.geometry, p=g.attributes.position, edges=new Map()
    let volume=0
    const key=i=>new T.Vector3().fromBufferAttribute(p,i).add(mesh.position).toArray().map(x=>Math.round(x*1e7)).join(',')
    for(let j=0;j<p.count;j+=3){
      const a=new T.Vector3().fromBufferAttribute(p,j).add(mesh.position)
      const b=new T.Vector3().fromBufferAttribute(p,j+1).add(mesh.position)
      const c=new T.Vector3().fromBufferAttribute(p,j+2).add(mesh.position)
      assert(b.clone().sub(a).cross(c.clone().sub(a)).length()>1e-12,'collapsed')
      volume+=a.dot(b.clone().cross(c))/6
      for(let k=0;k<3;k++){const e=[key(j+k),key(j+(k+1)%3)].sort().join('|');edges.set(e,(edges.get(e)||0)+1)}
    }
    assert(volume>0,id+' volume')
    for(const count of edges.values())assert.equal(count,2,id+' closed')
  }
  console.log(id,'closed pieces',n,'seams',pairs.size,'slots',fit.slots.length)
}
