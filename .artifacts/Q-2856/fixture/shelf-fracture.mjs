import * as T from 'three'
import {PIECE_ROWS,profileAt,surfacePoint} from './vase.js'

export const SHELF_FOOT_RHO=.16
const TAU=Math.PI*2
const DEG=Math.PI/180

function rngFor(seed){
  let a=(seed>>>0)||1
  return()=>{
    a=(a+0x6D2B79F5)|0
    let t=Math.imul(a^(a>>>15),1|a)
    t=(t+Math.imul(t^(t>>>7),61|t))^t
    return ((t^(t>>>14))>>>0)/4294967296
  }
}
const cross2=(ax,az,bx,bz)=>ax*bz-az*bx
const dist2=(a,b)=>Math.hypot(a.x-b.x,a.z-b.z)

function boundaryHit(o,dx,dz){
  const b=o.x*dx+o.z*dz
  const c=o.x*o.x+o.z*o.z-1
  const t=-b+Math.sqrt(Math.max(0,b*b-c))
  return {x:o.x+t*dx,z:o.z+t*dz,t}
}
function raySeg(o,dx,dz,a,b){
  const sx=b.x-a.x,sz=b.z-a.z
  const den=cross2(dx,dz,sx,sz)
  if(Math.abs(den)<1e-12)return null
  const ax=a.x-o.x,az=a.z-o.z
  const t=cross2(ax,az,sx,sz)/den
  const u=cross2(ax,az,dx,dz)/den
  if(t<0||u<-1e-9||u>1+1e-9)return null
  return {t,u,x:o.x+dx*t,z:o.z+dz*t}
}
function segsCross(a,b,c,d){
  const h=raySeg(a,b.x-a.x,b.z-a.z,c,d)
  return h&&h.t>1e-7&&h.t<1-1e-7&&h.u>1e-7&&h.u<1-1e-7?h:null
}
function polylineArc(points){
  const arc=[0]
  for(let i=1;i<points.length;i++)arc.push(arc[i-1]+dist2(points[i-1],points[i]))
  return arc
}
function samplePolyline(points,arc,f){
  const total=arc.at(-1), target=total*f
  let i=1
  while(i<arc.length-1&&arc[i]<target)i++
  const t=(target-arc[i-1])/Math.max(1e-12,arc[i]-arc[i-1])
  const a=points[i-1],b=points[i]
  const dx=b.x-a.x,dz=b.z-a.z,len=Math.hypot(dx,dz)||1
  return {x:a.x+dx*t,z:a.z+dz*t,tx:dx/len,tz:dz/len,arc:target}
}
function projectOnPolyline(points,arc,p){
  let best={d:Infinity,arc:0}
  for(let i=1;i<points.length;i++){
    const a=points[i-1],b=points[i]
    const dx=b.x-a.x,dz=b.z-a.z
    const l2=dx*dx+dz*dz
    const u=l2?Math.max(0,Math.min(1,((p.x-a.x)*dx+(p.z-a.z)*dz)/l2)):0
    const qx=a.x+dx*u,qz=a.z+dz*u
    const d=Math.hypot(p.x-qx,p.z-qz)
    if(d<best.d)best={d,arc:arc[i-1]+(arc[i]-arc[i-1])*u}
  }
  return best
}
function polyArea(points){
  let s=0
  for(let i=0;i<points.length;i++){
    const a=points[i],b=points[(i+1)%points.length]
    s+=a.x*b.z-b.x*a.z
  }
  return s/2
}
function pointInPolygon(p,points){
  let inside=false
  for(let i=0,j=points.length-1;i<points.length;j=i++){
    const a=points[i],b=points[j]
    if(((a.z>p.z)!==(b.z>p.z))&&(p.x<(b.x-a.x)*(p.z-a.z)/(b.z-a.z)+a.x))inside=!inside
  }
  return inside
}
function polygonCentroid(points,area){
  let cx=0,cz=0
  for(let i=0;i<points.length;i++){
    const a=points[i],b=points[(i+1)%points.length]
    const w=a.x*b.z-b.x*a.z
    cx+=(a.x+b.x)*w;cz+=(a.z+b.z)*w
  }
  return {x:cx/(6*area),z:cz/(6*area)}
}
function starAnchor(points){
  const area=polyArea(points)
  if(area<=1e-9)return null
  const centroid=polygonCentroid(points,area)
  const test=c=>{
    if(!pointInPolygon(c,points))return false
    for(let i=0;i<points.length;i++){
      const a=points[i],b=points[(i+1)%points.length]
      if(cross2(a.x-c.x,a.z-c.z,b.x-c.x,b.z-c.z)<-1e-8)return false
    }
    return true
  }
  if(test(centroid))return centroid
  const xs=points.map(p=>p.x),zs=points.map(p=>p.z)
  const minX=Math.min(...xs),maxX=Math.max(...xs),minZ=Math.min(...zs),maxZ=Math.max(...zs)
  let best=null,bestD=-1
  for(let ix=1;ix<=11;ix++)for(let iz=1;iz<=11;iz++){
    const c={x:minX+(maxX-minX)*ix/12,z:minZ+(maxZ-minZ)*iz/12}
    if(!test(c))continue
    let d=Infinity
    for(let i=0;i<points.length;i++){
      const a=points[i],b=points[(i+1)%points.length]
      const dx=b.x-a.x,dz=b.z-a.z,l2=dx*dx+dz*dz||1
      const u=Math.max(0,Math.min(1,((c.x-a.x)*dx+(c.z-a.z)*dz)/l2))
      d=Math.min(d,Math.hypot(c.x-(a.x+dx*u),c.z-(a.z+dz*u)))
    }
    if(d>bestD){bestD=d;best=c}
  }
  return best
}

const radiusMaps=new WeakMap()
function radiusMap(shape){
  let m=radiusMaps.get(shape)
  if(m)return m
  const r0=profileAt(shape,shape.baseCut)[0],r1=profileAt(shape,1)[0]
  let mono=r1>r0
  let prev=r0
  for(let i=1;i<=48&&mono;i++){
    const u=shape.baseCut+(1-shape.baseCut)*i/48
    const r=profileAt(shape,u)[0]
    if(r<prev-1e-9)mono=false
    prev=r
  }
  if(mono){
    m={mode:'radius',r0,r1}
  }else{
    const N=256,total=1-shape.baseCut
    const us=[],arcs=[0]
    let prev=profileAt(shape,shape.baseCut)
    for(let i=0;i<=N;i++){
      const u=shape.baseCut+total*i/N
      const cur=profileAt(shape,u)
      us.push(u)
      if(i>0)arcs.push(arcs[i-1]+Math.hypot(cur[0]-prev[0],cur[1]-prev[1]))
      prev=cur
    }
    m={mode:'arc',us,arcs,totalArc:arcs[N]}
  }
  radiusMaps.set(shape,m)
  return m
}
function uForArc(rm,target){
  const a=rm.arcs
  let lo=0,hi=a.length-1
  while(hi-lo>1){const mid=(lo+hi)>>1;if(a[mid]<target)lo=mid;else hi=mid}
  const t=(target-a[lo])/Math.max(1e-12,a[hi]-a[lo])
  return rm.us[lo]+(rm.us[hi]-rm.us[lo])*t
}
function uForRadius(shape,target,rm){
  let lo=shape.baseCut,hi=1
  for(let i=0;i<28;i++){
    const mid=(lo+hi)/2
    if(profileAt(shape,mid)[0]<target)lo=mid
    else hi=mid
  }
  return (lo+hi)/2
}
function exteriorAt(shape,X,Z){
  const rho=Math.hypot(X,Z)
  const a=Math.atan2(X,Z)
  const rm=radiusMap(shape)
  if(rho<=SHELF_FOOT_RHO){
    const f=rho/SHELF_FOOT_RHO
    const base=surfacePoint(shape,a,shape.baseCut)
    return {p:new T.Vector3(base.x*f,base.y,base.z*f),n:new T.Vector3(0,-1,0),rho,a}
  }
  const rawK=(rho-SHELF_FOOT_RHO)/(1-SHELF_FOOT_RHO)
  const fillet=.14
  const k=rawK<fillet?2*rawK*rawK/fillet-rawK*rawK*rawK/(fillet*fillet):rawK
  let u
  if(rm.mode==='radius'){
    const target=rm.r0+(rm.r1-rm.r0)*k
    u=uForRadius(shape,target,rm)
  }else if(rm.mode==='arc'){
    u=uForArc(rm,k*rm.totalArc)
  }else u=shape.baseCut+(1-shape.baseCut)*k
  const p=surfacePoint(shape,a,u)
  const eps=1e-4
  const pA1=surfacePoint(shape,a+eps,u),pA0=surfacePoint(shape,a-eps,u)
  const u0=Math.max(shape.baseCut,u-eps),u1=Math.min(1,u+eps)
  const du=surfacePoint(shape,a,u1).sub(surfacePoint(shape,a,u0))
  const da=pA1.sub(pA0)
  const n=da.cross(du).normalize()
  return {p,n,rho,a,u}
}

function makePrimary(f,rng){
  const K=f.cracks
  const gaps=Array.from({length:K},()=>0.78+rng()*0.72)
  const small=Math.floor(rng()*K)
  const big=(small+Math.floor(K/2))%K
  gaps[small]=0.26+0.028*Math.max(0,K-3)+rng()*0.06
  gaps[big]=2.10-0.055*Math.max(0,K-3)-rng()*0.25
  if(gaps[big]<gaps[small]+0.25)gaps[big]=gaps[small]+0.25
  const total=gaps.reduce((a,b)=>a+b,0)
  const impactDeg=f.impactDeg*DEG
  const I={x:f.impactR*Math.sin(impactDeg),z:f.impactR*Math.cos(impactDeg)}
  let ang=f.baseDeg*DEG
  const curves=[]
  for(let i=0;i<K;i++){
    const dx=Math.cos(ang),dz=Math.sin(ang)
    const hit=boundaryHit(I,dx,dz)
    const len=hit.t
    const amp=Math.min(.024,len*(0.032+rng()*0.026))
    const freq=1.2+rng()*1.15
    const phase=rng()*TAU
    const px=-dz,pz=dx
    const N=90
    const points=[]
    for(let j=0;j<=N;j++){
      const t=j/N
      const off=amp*Math.sin(Math.PI*t)*(Math.sin(freq*Math.PI*t+phase)*.75+Math.sin(2.3*Math.PI*t+phase*1.7)*.25)
      points.push({x:I.x+(hit.x-I.x)*t+px*off,z:I.z+(hit.z-I.z)*t+pz*off})
    }
    curves.push({kind:'primary',points,splits:[],start:I,end:hit,endAngle:Math.atan2(hit.z,hit.x)})
    ang+=gaps[i]/total*TAU
  }
  let crossing=false
  for(let i=0;i<K&&!crossing;i++)for(let j=i+1;j<K&&!crossing;j++){
    const A=curves[i].points,B=curves[j].points
    for(let a=2;a<A.length-1&&!crossing;a++)for(let b=2;b<B.length-1;b++){
      const h=segsCross(A[a],A[a+1],B[b],B[b+1])
      if(h&&dist2(h,I)>.03){crossing=true;break}
    }
  }
  return {I,curves,crossing}
}

function segDistPoint2(p,a,b){
  const dx=b.x-a.x,dz=b.z-a.z,l2=dx*dx+dz*dz||1
  const u=Math.max(0,Math.min(1,((p.x-a.x)*dx+(p.z-a.z)*dz)/l2))
  return Math.hypot(p.x-(a.x+dx*u),p.z-(a.z+dz*u))
}
function pathVerts(points,i,j,m){
  const out=[]
  let t=(i+1)%m,guard=0
  while(guard++<=m){
    out.push(points[t])
    if(t===j)break
    t=(t+1)%m
  }
  return out
}
function chordClear(poly,a,b){
  const dx=b.x-a.x,dz=b.z-a.z,l2=dx*dx+dz*dz
  if(l2<1e-8)return false
  for(const t of [.1,.3,.5,.7,.9]){
    if(!pointInPolygon({x:a.x+dx*t,z:a.z+dz*t},poly))return false
  }
  return true
}
function curveIndexAt(curves,p){
  let best=-1,bd=1e-5
  for(let ci=0;ci<curves.length;ci++){
    const c=curves[ci]
    for(let i=1;i<c.points.length;i++){
      const d=segDistPoint2(p,c.points[i-1],c.points[i])
      if(d<bd){bd=d;best=ci}
    }
  }
  return best
}
function addForks(shape,f,I,curves,boundarySpecials,rng){
  const totalFaces=f.cracks+f.forks
  const minPart=Math.max(.02,.22*Math.PI/totalFaces)
  for(let k=0;k<f.forks;k++){
    let done=false
    const graph=buildGraph(curves,boundarySpecials,0)
    const faces=graph.faces.slice().sort((a,b)=>b.areaChart-a.areaChart)
    const weighted=[]
    for(const face of faces){
      if(face.areaChart<2*minPart||face.points.length<4)continue
      weighted.push(face)
    }
    if(!weighted.length)return false
    const pool=weighted.slice(0,Math.min(5,weighted.length))
    for(let attempt=0;attempt<260&&!done;attempt++){
      const face=pool[Math.floor(rng()*pool.length)]
      const pts=face.points,m=pts.length
      const edges=[]
      for(let i=0;i<m;i++){
        const a=pts[i],b=pts[(i+1)%m]
        edges.push({i,a,b,rim:Math.abs(Math.hypot(a.x,a.z)-1)<1e-5&&Math.abs(Math.hypot(b.x,b.z)-1)<1e-5})
      }
      const startEdges=edges.filter(e=>!e.rim)
      const targetEdges=edges.filter(e=>!e.rim) // boundary target allowed separately below
      if(!startEdges.length)continue
      for(let tries=0;tries<90&&!done;tries++){
        const se=startEdges[Math.floor(rng()*startEdges.length)]
        const te=edges[Math.floor(rng()*edges.length)]
        const sep=(te.i-se.i+m)%m
        if(sep<2||sep>m-2)continue
        if(te.i===se.i)continue
        const t1=.22+rng()*.56,t2=.22+rng()*.56
        const S={x:se.a.x+(se.b.x-se.a.x)*t1,z:se.a.z+(se.b.z-se.a.z)*t1}
        let T={x:te.a.x+(te.b.x-te.a.x)*t2,z:te.a.z+(te.b.z-te.a.z)*t2}
        if(te.rim){
          const l=Math.hypot(T.x,T.z)||1
          T={x:T.x/l,z:T.z/l}
        }
        const len=dist2(S,T)
        if(len<.085)continue
        if(!chordClear(pts,S,te.rim?{x:te.a.x+(te.b.x-te.a.x)*t2,z:te.a.z+(te.b.z-te.a.z)*t2}:T))continue
        const polyA=[S,...pathVerts(pts,se.i,te.i,m),T]
        const polyB=[T,...pathVerts(pts,te.i,se.i,m),S]
        const aa=polyArea(polyA),ab=polyArea(polyB)
        if(aa<minPart||ab<minPart)continue
        if(Math.min(aa,ab)/Math.max(aa,ab)<.12)continue
        const parent=curveIndexAt(curves,S)
        if(parent<0)continue
        let targetCurve=-1,boundaryAngle=null
        if(te.rim){
          boundaryAngle=Math.atan2(T.z,T.x)
          const aa2=((boundaryAngle%TAU)+TAU)%TAU
          let close=false
          for(const a of boundarySpecials){
            const d=Math.abs(((a-aa2+Math.PI)%TAU+TAU)%TAU-Math.PI)
            if(d<.012){close=true;break}
          }
          if(close)continue
        }else{
          targetCurve=curveIndexAt(curves,T)
          if(targetCurve<0||targetCurve===parent)continue
        }
        const M=36
        const fpts=Array.from({length:M+1},(_,i)=>({x:S.x+(T.x-S.x)*i/M,z:S.z+(T.z-S.z)*i/M}))
        curves[parent].splits.push(S)
        if(targetCurve>=0)curves[targetCurve].splits.push(T)
        else boundarySpecials.push(boundaryAngle)
        curves.push({kind:'fork',points:fpts,splits:[],startParent:parent,start:S,target:T,targetCurve:targetCurve>=0?targetCurve:null,boundaryAngle})
        done=true
      }
    }
    if(!done)return false
  }
  return true
}

function rdp(points,tol){
  if(points.length<3)return points.slice()
  const a=points[0],b=points.at(-1)
  const dx=b.x-a.x,dz=b.z-a.z,l2=dx*dx+dz*dz||1
  let maxD=0,idx=-1
  for(let i=1;i<points.length-1;i++){
    const p=points[i]
    const u=Math.max(0,Math.min(1,((p.x-a.x)*dx+(p.z-a.z)*dz)/l2))
    const d=Math.hypot(p.x-(a.x+dx*u),p.z-(a.z+dz*u))
    if(d>maxD){maxD=d;idx=i}
  }
  if(maxD>tol&&idx>0){
    const left=rdp(points.slice(0,idx+1),tol)
    const right=rdp(points.slice(idx),tol)
    return left.slice(0,-1).concat(right)
  }
  return [a,b]
}
function simplifiedCurve(c,tol){
  const arc=polylineArc(c.points)
  const total=arc.at(-1)
  const breaks=[0,total]
  for(const s of c.splits){
    const pr=projectOnPolyline(c.points,arc,s)
    if(pr.d<1e-4&&pr.arc>1e-5&&pr.arc<total-1e-5)breaks.push(pr.arc)
  }
  breaks.sort((a,b)=>a-b)
  const uniq=[]
  for(const b of breaks)if(!uniq.length||b-uniq.at(-1)>1e-5)uniq.push(b)
  const out=[]
  for(let k=0;k<uniq.length-1;k++){
    const a0=uniq[k],a1=uniq[k+1]
    const chain=[]
    for(let i=0;i<c.points.length;i++)if(arc[i]>=a0-1e-9&&arc[i]<=a1+1e-9)chain.push(c.points[i])
    const start=samplePolyline(c.points,arc,a0/total),end=samplePolyline(c.points,arc,a1/total)
    const pa={x:start.x,z:start.z},pb={x:end.x,z:end.z}
    if(!chain.length||dist2(chain[0],pa)>1e-6)chain.unshift(pa)
    if(dist2(chain.at(-1),pb)>1e-6)chain.push(pb)
    const simp=rdp(chain,tol)
    for(const p of simp){
      if(!out.length||dist2(out.at(-1),p)>1e-7)out.push(p)
    }
  }
  if(out.length<2)out.push(...c.points.slice(1))
  return out
}
function buildGraph(curves,boundarySpecials,tol=.010){
  const nodes=[],nodeMap=new Map()
  function nodeFor(x,z){
    const key=Math.round(x*1e7)+','+Math.round(z*1e7)
    let id=nodeMap.get(key)
    if(id==null){
      id=nodes.length;nodeMap.set(key,id);nodes.push({x,z})
    }
    return id
  }
  const edges=new Map()
  function addEdge(a,b){
    if(a===b)return
    const key=a<b?a+','+b:b+','+a
    if(edges.has(key))throw new Error('duplicate fracture edge')
    edges.set(key,[a,b])
  }
  for(const c of curves){
    let pts
    if(tol>0)pts=simplifiedCurve(c,tol)
    else{
      const arc=polylineArc(c.points)
      const ordered=c.points.map((p,i)=>({arc:arc[i],p}))
      for(const sp of c.splits){
        const pr=projectOnPolyline(c.points,arc,sp)
        if(pr.d<1e-5)ordered.push({arc:pr.arc,p:sp})
      }
      ordered.sort((a,b)=>a.arc-b.arc)
      pts=ordered.map(item=>item.p)
    }
    let prev=null
    for(const p of pts){
      const id=nodeFor(p.x,p.z)
      if(prev!=null&&prev!==id)addEdge(prev,id)
      prev=id
    }
  }
  const angles=[...new Set(boundarySpecials.map(a=>((a%TAU)+TAU)%TAU))].sort((a,b)=>a-b)
  const ring=[]
  const maxStep=TAU/72
  for(let i=0;i<angles.length;i++){
    const a0=angles[i],a1=i+1<angles.length?angles[i+1]:angles[0]+TAU
    const delta=a1-a0
    if(delta<1e-7)continue
    const steps=Math.max(1,Math.ceil(delta/maxStep))
    for(let s=0;s<steps;s++){
      const a=a0+delta*s/steps
      ring.push(nodeFor(Math.cos(a),Math.sin(a)))
    }
  }
  for(let i=0;i<ring.length;i++)addEdge(ring[i],ring[(i+1)%ring.length])

  const adj=Array.from({length:nodes.length},()=>[])
  for(const [a,b] of edges.values()){adj[a].push(b);adj[b].push(a)}
  for(let i=0;i<nodes.length;i++){
    adj[i].sort((a,b)=>Math.atan2(nodes[a].z-nodes[i].z,nodes[a].x-nodes[i].x)-Math.atan2(nodes[b].z-nodes[i].z,nodes[b].x-nodes[i].x))
  }
  const seen=new Set(),faces=[]
  for(const [a,b] of edges.values())for(const [u,v] of [[a,b],[b,a]]){
    const startKey=u+'>'+v
    if(seen.has(startKey))continue
    const cycle=[]
    let cu=u,cv=v,guard=0
    while(guard++<100000){
      const key=cu+'>'+cv
      if(seen.has(key))break
      seen.add(key)
      cycle.push(cu)
      const list=adj[cv]
      const idx=list.indexOf(cu)
      if(idx<0)throw new Error('broken adjacency')
      const nw=list[(idx-1+list.length)%list.length]
      cu=cv;cv=nw
      if(cu===u&&cv===v)break
    }
    if(cycle.length<3)continue
    const pts=cycle.map(i=>nodes[i])
    const area=polyArea(pts)
    if(area>1e-7)faces.push({nodeIds:cycle,points:pts,areaChart:area})
  }
  return {nodes,edges:[...edges.values()],faces}
}

function starTopArea(shape,points,anchor,rings=4){
  const m=points.length
  const center=exteriorAt(shape,anchor.x,anchor.z).p
  const ringVerts=[]
  for(let k=1;k<=rings;k++)ringVerts.push(points.map(p=>exteriorAt(shape,anchor.x+(p.x-anchor.x)*k/rings,anchor.z+(p.z-anchor.z)*k/rings).p))
  let area=0
  const tri=(a,b,c)=>area+=b.clone().sub(a).cross(c.clone().sub(a)).length()/2
  for(let i=0;i<m;i++){
    const j=(i+1)%m
    tri(center,ringVerts[0][i],ringVerts[0][j])
    for(let k=1;k<rings;k++){
      tri(ringVerts[k-1][i],ringVerts[k][i],ringVerts[k][j])
      tri(ringVerts[k-1][i],ringVerts[k][j],ringVerts[k-1][j])
    }
  }
  return area
}


function densifyCurveOnSurface(shape,points,maxStep=.0015){
  const out=[]
  for(let i=0;i<points.length;i++){
    const p=points[i]
    if(i)out.push(p)
    else out.push({x:p.x,z:p.z})
    if(i+1>=points.length)break
    const q=points[i+1]
    const probes=[]
    for(let j=0;j<=8;j++){
      const t=j/8
      probes.push(exteriorAt(shape,p.x+(q.x-p.x)*t,p.z+(q.z-p.z)*t).p)
    }
    let len=0
    for(let j=1;j<probes.length;j++)len+=probes[j].distanceTo(probes[j-1])
    const n=Math.max(1,Math.ceil(len/maxStep))
    for(let j=1;j<n;j++){
      const t=j/n
      out.push({x:p.x+(q.x-p.x)*t,z:p.z+(q.z-p.z)*t})
    }
  }
  return out
}
function densifyFractureCurves(shape,curves,maxStep=.0015){
  for(const curve of curves)curve.points=densifyCurveOnSurface(shape,curve.points,maxStep)
}

function buildOnce(shape,attempt,ratioMax=Infinity){
  const f=shape.fracture
  if(!f)throw new Error('no fracture config for '+shape.label)
  const seedUsed=f.seed*100+attempt
  const rng=rngFor(seedUsed)
  const {I,curves,crossing}=makePrimary(f,rng)
  if(crossing)return null
  const boundaryAngles=curves.map(c=>((c.endAngle%TAU)+TAU)%TAU)
  if(!addForks(shape,f,I,curves,boundaryAngles,rng))return null
  densifyFractureCurves(shape,curves)
  const g=buildGraph(curves,boundaryAngles,0)
  const K=f.cracks,F=f.forks
  if(g.faces.length!==K+F)return null
  const faces=[]
  for(const face of g.faces){
    const anchor=starAnchor(face.points)
    if(!anchor)return null
    const area=starTopArea(shape,face.points,anchor,4)
    if(!(area>1e-7))return null
    faces.push({...face,anchor,area})
  }
  const areas=faces.map(f=>f.area)
  const min=Math.min(...areas),max=Math.max(...areas)
  if(!(max/min>=3)||max/min>ratioMax)return null
  const curvesOut=curves.map(c=>({kind:c.kind,points:c.points.map(p=>({x:p.x,z:p.z})),splits:(c.splits||[]).map(p=>({x:p.x,z:p.z})),startParent:c.startParent,targetCurve:c.targetCurve,boundaryAngle:c.boundaryAngle}))
  return {
    impact:{x:I.x,z:I.z,chartR:f.impactR,deg:f.impactDeg},
    seedUsed,counts:{cracks:K,forks:F},
    faces,curves:curvesOut,
    stats:{faces:faces.length,minArea:min,maxArea:max,ratio:max/min,areaSum:areas.reduce((a,b)=>a+b,0)}
  }
}

export function buildFractureNetwork(row,opts={}){
  const shape=typeof row==='string'?PIECE_ROWS[row]:row
  const maxAttempts=opts.maxAttempts??80
  const ratioMax=opts.ratioMax??32
  for(let attempt=0;attempt<maxAttempts;attempt++){
    const net=buildOnce(shape,attempt,ratioMax)
    if(net)return net
  }
  for(let attempt=0;attempt<maxAttempts;attempt++){
    const net=buildOnce(shape,attempt)
    if(net)return net
  }
  throw new Error('could not build fracture network for '+shape.label)
}

export function fractureGraph(row,opts){
  const net=buildFractureNetwork(row,opts)
  return {...net,faces:net.faces.map(f=>({points:f.points,anchor:f.anchor,area:f.area,areaChart:f.areaChart}))}
}

function makeWallTriangles(out,topI,topJ,botI,botJ){
  const tris=[[topJ,topI,botI],[topJ,botI,botJ]]
  for(const tri of tris){
    const [a,b,c]=tri
    const nx=(b.y-a.y)*(c.z-a.z)-(b.z-a.z)*(c.y-a.y)
    const ny=(b.z-a.z)*(c.x-a.x)-(b.x-a.x)*(c.z-a.z)
    const nz=(b.x-a.x)*(c.y-a.y)-(b.y-a.y)*(c.x-a.x)
    const l=Math.hypot(nx,ny,nz)||1
    const n=[nx/l,ny/l,nz/l]
    for(const v of tri){
      out.pos.push(v.x,v.y,v.z)
      out.nrm.push(n[0],n[1],n[2])
      out.uv.push((v.x+v.z)*9,v.y*32)
    }
  }
}

function buildShardMesh(face,shape,materials,index){
  const raw=face.points,anchor=face.anchor??starAnchor(raw)
  if(!anchor)throw new Error('shard boundary is not star-shaped')
  const points=raw
  const m=points.length
  let maxR=0
  const edges=[]
  for(let i=0;i<m;i++){
    const a=points[i],b=points[(i+1)%m]
    maxR=Math.max(maxR,dist2(a,anchor))
    edges.push(dist2(a,b))
  }
  edges.sort((a,b)=>a-b)
  const medianEdge=edges[Math.floor(edges.length/2)]||.05
  const rm=radiusMap(shape)
  const ringStep=rm.mode==='arc'?.015:.03
  const rings=Math.max(3,Math.min(80,Math.ceil(maxR/ringStep)))
  const footRho=SHELF_FOOT_RHO
  const scaleRows=points.map(p=>{
    const dx=p.x-anchor.x,dz=p.z-anchor.z
    const aa=dx*dx+dz*dz,bb=2*(anchor.x*dx+anchor.z*dz),cc=anchor.x*anchor.x+anchor.z*anchor.z-footRho*footRho
    let cross=0
    if(aa>1e-12){
      const disc=bb*bb-4*aa*cc
      if(disc>=0){
        const root=Math.sqrt(disc)
        for(const t of [(-bb-root)/(2*aa),(-bb+root)/(2*aa)])if(t>.03&&t<.97){cross=t;break}
      }
    }
    const scales=[0]
    if(cross>.08&&cross<.92){
      const kf=Math.max(1,Math.min(rings-1,Math.round(cross*rings)))
      for(let k=1;k<=rings;k++)scales.push(k<=kf?cross*k/kf:cross+(1-cross)*(k-kf)/(rings-kf))
    }else{
      for(let k=1;k<=rings;k++)scales.push(k/rings)
    }
    return scales
  })
  const verts2=[[anchor.x,anchor.z]]
  for(let k=1;k<=rings;k++)for(let i=0;i<points.length;i++){
    const p=points[i],scale=scaleRows[i][k]
    verts2.push([anchor.x+(p.x-anchor.x)*scale,anchor.z+(p.z-anchor.z)*scale])
  }
  const ext=verts2.map(([x,z])=>exteriorAt(shape,x,z))
  const topP=ext.map(e=>e.p)
  const topN=ext.map(e=>e.n)
  const botP=ext.map(e=>e.p.clone().addScaledVector(e.n,-shape.wall))
  const botN=ext.map(e=>e.n.clone().negate())
  const idx=(k,i)=>1+(k-1)*m+((i%m)+m)%m
  const alignScore=tri=>{
    const [a,b,c]=tri
    const cr=topP[b].clone().sub(topP[a]).cross(topP[c].clone().sub(topP[a]))
    const l=cr.length()
    if(l<1e-14)return -1
    const avg=topN[a].clone().add(topN[b]).add(topN[c])
    if(avg.lengthSq()<1e-20)return -1
    return cr.dot(avg)/(l*avg.length())
  }
  const topTris=[]
  for(let i=0;i<m;i++){
    const j=(i+1)%m
    topTris.push([0,idx(1,i),idx(1,j)])
    for(let k=1;k<rings;k++){
      const ai=idx(k,i),aj=idx(k,j),bi=idx(k+1,i),bj=idx(k+1,j)
      const A=[[ai,bi,bj],[ai,bj,aj]]
      const B=[[ai,bi,aj],[bi,bj,aj]]
      const sa=Math.min(alignScore(A[0]),alignScore(A[1]))
      const sb=Math.min(alignScore(B[0]),alignScore(B[1]))
      if(sb>sa)topTris.push(...B)
      else topTris.push(...A)
    }
  }
  const out={pos:[],nrm:[],uv:[]}
  const push=(p,n)=>{out.pos.push(p.x,p.y,p.z);out.nrm.push(n.x,n.y,n.z);out.uv.push(.9+p.x*2.35,.35+p.z*2.32)}
  let topArea=0
  for(const [a,b,c] of topTris){
    push(topP[a],topN[a]);push(topP[b],topN[b]);push(topP[c],topN[c])
    topArea+=topP[b].clone().sub(topP[a]).cross(topP[c].clone().sub(topP[a])).length()/2
  }
  for(const [a,b,c] of topTris){push(botP[a],botN[a]);push(botP[c],botN[c]);push(botP[b],botN[b])}
  const clayStart=out.pos.length/3
  for(let i=0;i<m;i++){
    const ia=idx(rings,i),ib=idx(rings,(i+1)%m)
    makeWallTriangles(out,topP[ia],topP[ib],botP[ia],botP[ib])
  }
  const g=new T.BufferGeometry()
  g.setAttribute('position',new T.Float32BufferAttribute(out.pos,3))
  g.setAttribute('normal',new T.Float32BufferAttribute(out.nrm,3))
  g.setAttribute('uv',new T.Float32BufferAttribute(out.uv,2))
  g.addGroup(0,clayStart,0)
  g.addGroup(clayStart,out.pos.length/3-clayStart,1)
  g.computeBoundingBox()
  const mesh=new T.Mesh(g,materials)
  mesh.name='Shard_'+String(index+1).padStart(2,'0')
  mesh.castShadow=mesh.receiveShadow=true
  g.boundingBox.getCenter(mesh.position)
  g.translate(-mesh.position.x,-mesh.position.y,-mesh.position.z)
  const outline=points.map(q=>exteriorAt(shape,q.x,q.z).p.clone())
  return {mesh,topArea,outline}
}

function seamPath(shape,points,phase){
  const arc=polylineArc(points)
  const total=arc.at(-1)||1
  const out=[]
  for(let i=0;i<points.length;i++){
    const e=exteriorAt(shape,points[i].x,points[i].z)
    const gap=(.00046*Math.sin(arc[i]/total*TAU*2.3+phase)+.00028*Math.sin(arc[i]/total*TAU*5.1+phase*1.7))*.9
    out.push({p:e.p,n:e.n,gap})
  }
  return out
}


function surfaceMeshIndex(meshes){
  const cell=.00025,grid=new Map(),tris=[]
  const key=(x,y,z)=>x+','+y+','+z
  const a=new T.Vector3(),b=new T.Vector3(),c=new T.Vector3()
  const na=new T.Vector3(),nb=new T.Vector3(),nc=new T.Vector3()
  for(const mesh of meshes){
    const pos=mesh.geometry.attributes.position,nrm=mesh.geometry.attributes.normal
    const group=mesh.geometry.groups.find(g=>g.materialIndex===0)
    const start=group?.start??0,end=group?group.start+group.count:pos.count
    for(let i=start;i<end;i+=3){
      a.fromBufferAttribute(pos,i).add(mesh.position)
      b.fromBufferAttribute(pos,i+1).add(mesh.position)
      c.fromBufferAttribute(pos,i+2).add(mesh.position)
      na.fromBufferAttribute(nrm,i)
      nb.fromBufferAttribute(nrm,i+1)
      nc.fromBufferAttribute(nrm,i+2)
      const n=na.clone().add(nb).add(nc)
      if(n.lengthSq()<1e-16)continue
      n.normalize()
      const id=tris.length
      tris.push({a:a.clone(),b:b.clone(),c:c.clone(),n})
      for(const v of [a,b,c]){
        const k=key(Math.floor(v.x/cell),Math.floor(v.y/cell),Math.floor(v.z/cell))
        if(!grid.has(k))grid.set(k,[])
        grid.get(k).push({x:v.x,y:v.y,z:v.z,tri:id})
      }
    }
  }
  function incidentIds(p,radius=.00035){
    const out=new Set()
    const lo=[p.x-radius,p.y-radius,p.z-radius].map(v=>Math.floor(v/cell))
    const hi=[p.x+radius,p.y+radius,p.z+radius].map(v=>Math.floor(v/cell))
    for(let ix=lo[0];ix<=hi[0];ix++)for(let iy=lo[1];iy<=hi[1];iy++)for(let iz=lo[2];iz<=hi[2];iz++){
      for(const v of grid.get(key(ix,iy,iz))??[]){
        if(Math.hypot(p.x-v.x,p.y-v.y,p.z-v.z)<=radius)out.add(v.tri)
      }
    }
    return [...out]
  }
  const triangle=new T.Triangle(),closest=new T.Vector3()
  function distance(p,tri){
    triangle.set(tri.a,tri.b,tri.c)
    triangle.closestPointToPoint(p,closest)
    return closest.distanceTo(p)
  }
  const coarse=.0016,cells=new Map()
  tris.forEach((t,id)=>{
    const lo=['x','y','z'].map(k=>Math.floor(Math.min(t.a[k],t.b[k],t.c[k])/coarse))
    const hi=['x','y','z'].map(k=>Math.floor(Math.max(t.a[k],t.b[k],t.c[k])/coarse))
    for(let x=lo[0];x<=hi[0];x++)for(let y=lo[1];y<=hi[1];y++)for(let z=lo[2];z<=hi[2];z++){
      const k=key(x,y,z)
      if(!cells.has(k))cells.set(k,[])
      cells.get(k).push(id)
    }
  })
  function within(p,r){
    const out=new Set(),lo=[p.x-r,p.y-r,p.z-r].map(v=>Math.floor(v/coarse)),hi=[p.x+r,p.y+r,p.z+r].map(v=>Math.floor(v/coarse))
    for(let x=lo[0];x<=hi[0];x++)for(let y=lo[1];y<=hi[1];y++)for(let z=lo[2];z<=hi[2];z++)for(const id of cells.get(key(x,y,z))??[])out.add(id)
    return [...out].filter(id=>distance(p,tris[id])<=r)
  }
  function signed(p,ids){
    let hit=null,d=Infinity
    for(const id of ids){
      const e=distance(p,tris[id])
      if(e<d){d=e;hit={n:tris[id].n,d:p.clone().sub(closest).dot(tris[id].n)}}
    }
    return hit
  }
  return {tris,within,signed}
}

// Gold rides above whatever glaze is nearest, so in a hollow it leans away from the bank that would cover it.
function conformSeamLine(line,index,baseRelief){
  const top=.00032*baseRelief,low=.00018,at=new T.Vector3()
  for(const point of line){
    const near=index.within(point.p,.0016)
    const start=point.n.clone()
    let best={score:-Infinity,n:start,h:top}
    const n=start.clone()
    for(let turn=0;turn<6;turn++){
      let blocker=null
      for(const h of [top,.0005,.00042,.00034]){
        const hit=index.signed(at.copy(point.p).addScaledVector(n,h),near)
        if(!hit)continue
        const score=hit.d>=low&&hit.d<=.00058?1+h:Math.min(hit.d-low,.00058-hit.d)
        if(score>best.score)best={score,n:n.clone(),h}
        blocker??=hit.n
      }
      if(best.score>=1||!blocker)break
      n.addScaledVector(blocker,.35).normalize()
    }
    point.n=best.n
    point.lift=best.h/top
  }
}

function buildPieceFromNet(shape,net,row,rowId,Glaze,Clay){
  const bowl=new T.Group(),outlines=[],lines=[],cuts=[]
  const areas=[]
  let badNormals=0,totalTris=0,minVolume=Infinity,allVolumes=true
  for(let i=0;i<net.faces.length;i++){
    const built=buildShardMesh(net.faces[i],shape,[Glaze,Clay],i)
    bowl.add(built.mesh)
    outlines.push(built.outline)
    areas.push(built.topArea)
    const g=built.mesh.geometry,pos=g.attributes.position,nrm=g.attributes.normal
    const key=j=>new T.Vector3().fromBufferAttribute(pos,j).add(built.mesh.position).toArray().map(x=>Math.round(x*1e7)).join(',')
    const edges=new Map()
    let vol=0
    for(let j=0;j<pos.count;j+=3){
      const a=new T.Vector3().fromBufferAttribute(pos,j).add(built.mesh.position)
      const b=new T.Vector3().fromBufferAttribute(pos,j+1).add(built.mesh.position)
      const c=new T.Vector3().fromBufferAttribute(pos,j+2).add(built.mesh.position)
      vol+=a.dot(b.clone().cross(c))/6
      const cr=b.clone().sub(a).cross(c.clone().sub(a))
      const n=new T.Vector3().fromBufferAttribute(nrm,j)
      if(cr.dot(n)<=0)badNormals++
      totalTris++
      for(let k=0;k<3;k++){
        const e=key(j+k)+'>'+key(j+(k+1)%3)
        edges.set(e,1)
      }
    }
    for(const e of edges.keys()){
      const [a,b]=e.split('>')
      if(!edges.has(b+'>'+a))throw new Error('open shard '+shape.label+' '+built.mesh.name)
    }
    if(vol<=0)allVolumes=false
    if(vol<minVolume)minVolume=vol
  }
  const min=Math.min(...areas),max=Math.max(...areas)
  if(!(max/min>=3))throw new Error('fracture area ratio below 3 for '+shape.label)
  const meshIndex=surfaceMeshIndex(bowl.children.filter(m=>m.isMesh))
  net.curves.forEach((curve,ci)=>{
    const phase=ci*.73+shape.fracture.seed*.11
    const base=curve.points,arc=polylineArc(base),ordered=base.map((p,i)=>({arc:arc[i],p}))
    for(const sp of curve.splits||[]){
      const pr=projectOnPolyline(base,arc,sp)
      if(pr.d<1e-5&&pr.arc>1e-6&&pr.arc<arc.at(-1)-1e-6)ordered.push({arc:pr.arc,p:sp})
    }
    ordered.sort((a,b)=>a.arc-b.arc)
    const seamPts=[]
    for(const item of ordered){
      if(!seamPts.length||dist2(seamPts.at(-1),item.p)>1e-7)seamPts.push(item.p)
    }
    const front=seamPath(shape,seamPts,phase)
    const back=front.map(v=>{
      const p=v.p.clone().addScaledVector(v.n,-shape.wall)
      return {p,n:v.n.clone().negate(),gap:v.gap}
    })
    conformSeamLine(front,meshIndex,1.8)
    conformSeamLine(back,meshIndex,1.8)
    const fi=lines.length
    lines.push(front,back)
    cuts.push([101+ci,fi,0,front.length-1,fi+1])
  })
  const views=[{yaw:0,inside:false,cuts}]
  const seams={lines,views,reveal:{pitch:-.2,href:'?piece='+rowId,label:'Mend the '+(shape.noun??'piece')+' again'},gold:shape.gold}
  const fit={layout:rowId,label:shape.label,slots:shape.slots,angles:shape.angles,outlines,radius:shape.radius,tolerance:shape.tolerance}
  return {bowl,seams,fit,row:shape,fracture:{...net,areas,attempt:net.seedUsed%100,normalDisagree:badNormals,totalTris,minVolume,allVolumes,stats:{...net.stats,faces:net.faces.length,minArea:min,maxArea:max,ratio:max/min,areaSum:areas.reduce((a,b)=>a+b,0),approxRatio:net.stats.ratio}}}
}

export function fracturedPiece({Glaze,Clay,row='02'}={}){
  const shape=typeof row==='string'?PIECE_ROWS[row]:row
  if(!shape)throw Error('unknown Kintsugi shelf row '+row)
  const rowId=typeof row==='string'?row:'custom'
  let best=null
  for(let attempt=0;attempt<60;attempt++){
    const net=buildOnce(shape,attempt,32)
    if(!net)continue
    const built=buildPieceFromNet(shape,net,row,rowId,Glaze,Clay)
    const badFrac=built.fracture.normalDisagree/built.fracture.totalTris
    const good=built.fracture.allVolumes&&badFrac<.05
    if(good)return built
    if(!best||(built.fracture.allVolumes&&!best.fracture.allVolumes)||(built.fracture.allVolumes===best.fracture.allVolumes&&badFrac<best.fracture.normalDisagree/best.fracture.totalTris))best=built
  }
  if(best)return best
  throw new Error('could not build shelf piece for '+shape.label)
}

export function makeBrokenPoses(shards,seed=0){
  const rnd=(i,s=0)=>{const x=Math.sin(i*127.1+s*311.7+seed*41.3)*43758.5453;return x-Math.floor(x)}
  return shards.map((mesh,i)=>{
    const homePos=mesh.position.clone(),homeQuat=mesh.quaternion.clone()
    const radial=new T.Vector3(homePos.x,0,homePos.z)
    if(radial.lengthSq()<1e-8)radial.set(Math.sin((i+1)*2.4),0,Math.cos((i+1)*2.4))
    radial.normalize()
    const side=new T.Vector3(radial.z,0,-radial.x)
    const h1=rnd(i+1),h2=rnd(i+7),h3=rnd(i+17),h4=rnd(i+29)
    const bs=mesh.geometry.boundingSphere?.radius??.025
    const gap=.004+bs*.16+h1*.006
    const brokenPos=homePos.clone().addScaledVector(radial,gap).addScaledVector(side,(h2-.5)*.006)
    brokenPos.y=homePos.y+.003+h3*.010
    const qTilt=new T.Quaternion().setFromAxisAngle(side,(h2-.5)*.42)
    const qYaw=new T.Quaternion().setFromAxisAngle(new T.Vector3(0,1,0),(h4-.5)*.38)
    const brokenQuat=qTilt.multiply(qYaw).multiply(homeQuat)
    return {mesh,homePos,homeQuat,brokenPos,brokenQuat}
  })
}
