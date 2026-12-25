import * as T from 'three'
const V=T.Vector3
// Cells may share a number; the ray test sorts out strangers.
const cellId=(x,y,z)=>(x*73856093)^(y*19349663)^(z*83492791)
// Finds the glaze under a point: triangles in a grid of small cells, in the space of `root`.
export function surfaceOf(root,cell=.004){
  root.updateWorldMatrix(true,true)
  const back=root.matrixWorld.clone().invert(),cells=new Map(),tris=[]
  root.traverse(m=>{
    if(!m.isMesh||m.userData.ribbons)return
    const g=m.geometry,pos=g.attributes.position,nor=g.attributes.normal,index=g.index,to=back.clone().multiply(m.matrixWorld),turn=new T.Matrix3().getNormalMatrix(to)
    const p=[],n=[]
    for(let i=0;i<pos.count;i++){p.push(new V().fromBufferAttribute(pos,i).applyMatrix4(to));n.push(new V().fromBufferAttribute(nor,i).applyMatrix3(turn).normalize())}
    const count=index?index.count:pos.count
    for(let i=0;i<count;i+=3){
      const [a,b,c]=[0,1,2].map(k=>index?index.getX(i+k):i+k),t={a:p[a],b:p[b],c:p[c],na:n[a],nb:n[b],nc:n[c]}
      const id=tris.push(t)-1,lo=t.a.clone().min(t.b).min(t.c),hi=t.a.clone().max(t.b).max(t.c)
      for(let x=Math.floor(lo.x/cell);x<=Math.floor(hi.x/cell);x++)for(let y=Math.floor(lo.y/cell);y<=Math.floor(hi.y/cell);y++)for(let z=Math.floor(lo.z/cell);z<=Math.floor(hi.z/cell);z++){
        const key=cellId(x,y,z);let list=cells.get(key);if(!list)cells.set(key,list=[]);list.push(id)
      }
    }
  })
  const ray=new T.Ray(),hit=new V(),bary=new V(),q=new V(),seen=new Uint32Array(tris.length);let turn=0
  // Height of the glaze above `point` along `normal`, with its own normal, or null over an open crack.
  return function under(point,normal,reach=.0028){
    const start=point.clone().addScaledVector(normal,reach),down=normal.clone().negate();turn++
    ray.set(start,down);let best=null
    // Every place the line enters a next cell; between two of them it stays in one cell.
    const long=reach*2,cuts=[0,long]
    for(const k of ['x','y','z']){
      const from=start[k],to=from+down[k]*long
      for(let i=Math.floor(Math.min(from,to)/cell)+1;i*cell<Math.max(from,to);i++)cuts.push((i*cell-from)/down[k])
    }
    cuts.sort((x,y)=>x-y)
    for(let s=1;s<cuts.length;s++){
      q.copy(start).addScaledVector(down,(cuts[s-1]+cuts[s])/2)
      const key=cellId(Math.floor(q.x/cell),Math.floor(q.y/cell),Math.floor(q.z/cell))
      for(const id of cells.get(key)??[]){
        if(seen[id]===turn)continue;seen[id]=turn
        const t=tris[id]
        if(!ray.intersectTriangle(t.a,t.b,t.c,false,hit))continue
        const far=hit.distanceTo(start);if(far>long)continue
        T.Triangle.getBarycoord(hit,t.a,t.b,t.c,bary)
        const n=t.na.clone().multiplyScalar(bary.x).addScaledVector(t.nb,bary.y).addScaledVector(t.nc,bary.z).normalize()
        if(n.dot(normal)<.35)continue // the broken face of a shard is not the glaze
        const height=reach-far;if(!best||Math.abs(height)<Math.abs(best.height))best={height,n}
      }
    }
    return best
  }
}
