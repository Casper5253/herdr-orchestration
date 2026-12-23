// Q-2650 final: before/after measured table + independent topology/determinism checks
// before = exact Q-2648 module (byte-identical, unchanged); after = paramref module.
import * as before from '../Q-2650/shards-refined.mjs'
import * as after from './shards-param.mjs'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'

let failures = 0
function assert(cond, msg) { if (!cond) { failures++; console.error('FAIL:', msg) } }
function area(p){let a=0;for(let i=0;i<p.length;i++){const u=p[i],v=p[(i+1)%p.length];a+=u[0]*v[1]-v[0]*u[1]}return a/2}
function per(p){let s=0;for(let i=0;i<p.length;i++){const u=p[i],v=p[(i+1)%p.length];s+=Math.hypot(v[0]-u[0],v[1]-u[1])}return s}
function metrics(L) {
  let minWidth=Infinity,minCorner=180,acute=0
  const areas=[]
  for (const poly of L.pieces) {
    const a=Math.abs(area(poly)); areas.push(a)
    const w=2*a/per(poly); if(w<minWidth)minWidth=w
    for (let i=0;i<poly.length;i++){
      const p=poly[i],q=poly[(i+1)%poly.length],o=poly[(i-1+poly.length)%poly.length]
      const v1=[o[0]-p[0],o[1]-p[1]],v2=[q[0]-p[0],q[1]-p[1]]
      const l1=Math.hypot(...v1),l2=Math.hypot(...v2)
      if(l1<1e-9||l2<1e-9)continue
      const cosA=(v1[0]*v2[0]+v1[1]*v2[1])/(l1*l2)
      const ang=Math.acos(Math.max(-1,Math.min(1,cosA)))
      const cross=v1[0]*v2[1]-v1[1]*v2[0]
      if(cross<0){const deg=ang*180/Math.PI;if(deg<minCorner)minCorner=deg;if(deg<15)acute++}
    }
  }
  return {minWidth,minCorner,acute,ratio:Math.max(...areas)/Math.min(...areas),smallArea:Math.min(...areas)}
}
console.log('paramref sha256:', createHash('sha256').update(readFileSync(new URL('./shards-param.mjs', import.meta.url))).digest('hex'))
const rows=[]
const layouts=new Map()
for (const id of before.BREAK_IDS) {
  const Lb=before.breakLayout(id), La=after.breakLayout(id)
  layouts.set(id, La)
  const mb=metrics(Lb), ma=metrics(La)
  rows.push({id,
    wB:+mb.minWidth.toFixed(4), wA:+ma.minWidth.toFixed(4),
    cB:+mb.minCorner.toFixed(1), cA:+ma.minCorner.toFixed(1),
    aB:mb.acute, aA:ma.acute,
    rB:+mb.ratio.toFixed(1), rA:+ma.ratio.toFixed(1),
    sB:+mb.smallArea.toFixed(5), sA:+ma.smallArea.toFixed(5),
    pieces:La.pieces.length, salt:La.salt})
}
console.log('ROWS '+JSON.stringify(rows))
// independent topology/determinism on paramref layouts
function pointInPoly(x,y,poly){let inside=false;for(let i=0,j=poly.length-1;i<poly.length;j=i++){const xi=poly[i][0],yi=poly[i][1],xj=poly[j][0],yj=poly[j][1];if((yi>y)!==(yj>y)&&x<((xj-xi)*(y-yi))/(yj-yi)+xi)inside=!inside}return inside}
function distPtSeg(p,a,b){const ex=b[0]-a[0],ey=b[1]-a[1];const L2=ex*ex+ey*ey;if(!L2)return Math.hypot(p[0]-a[0],p[1]-a[1]);let t=((p[0]-a[0])*ex+(p[1]-a[1])*ey)/L2;t=t<0?0:t>1?1:t;return Math.hypot(p[0]-(a[0]+ex*t),p[1]-(a[1]+ey*t))}
for (const id of after.BREAK_IDS) {
  const L=layouts.get(id), tag='param-id'+id
  const L2=after.breakLayout(id)
  assert(JSON.stringify(L.pieces)===JSON.stringify(L2.pieces), tag+' not deterministic')
  const areas=L.pieces.map(area)
  const cov=areas.reduce((s,a)=>s+a,0)
  assert(Math.abs(cov-Math.PI)<0.02, `${tag} coverage err ${(cov-Math.PI).toFixed(4)}`)
  areas.forEach((a,i)=>assert(a>0,`${tag} piece ${i} CW`))
  let multi=0
  for(let s=0;s<1500;s++){const ang=(s*2.399963229728653)%(Math.PI*2),r=Math.sqrt((s+0.5)/1500);let count=0;for(const poly of L.pieces)if(pointInPoly(Math.cos(ang)*r,Math.sin(ang)*r,poly))count++;if(count>1)multi++}
  assert(multi===0,`${tag} ${multi} overlapping samples`)
  let bad=0,tot=0
  for(const e of L.seams.edges){
    if(e.kind!=='crack')continue
    const a=L.seams.nodes[e.a],b=L.seams.nodes[e.b]
    const m=[(a[0]+b[0])/2,(a[1]+b[1])/2]
    let on=0
    for(const poly of L.pieces){for(let i=0;i<poly.length;i++){if(distPtSeg(m,poly[i],poly[(i+1)%poly.length])<1e-7){on++;break}}}
    tot++;if(on!==2)bad++
  }
  assert(bad===0,`${tag} ${bad}/${tot} seams not exactly 2-piece shared`)
  assert(L.cracks.filter(c=>c.kind==='fork').length>=1,tag+' no fork')
  assert(L.cracks.filter(c=>c.endType==='termination'&&c.hit&&c.hit.crack!==c.parent).length>=1,tag+' no termination')
  assert(Math.max(...areas)/Math.min(...areas)>=3,tag+' ratio < 3')
}
const imps=after.BREAK_IDS.map(id=>layouts.get(id).impact)
for(let i=0;i<imps.length;i++)for(let j=i+1;j<imps.length;j++)assert(Math.hypot(imps[i].x-imps[j].x,imps[i].y-imps[j].y)>0.05,'impact collision')
const cc=[],fc=[],pairs=new Set()
for(const id of after.BREAK_IDS){
  const L=layouts.get(id)
  const f=L.cracks.filter(c=>c.kind==='fork').length
  assert(!pairs.has(L.cracks.length+'/'+f),'dup count pair')
  pairs.add(L.cracks.length+'/'+f)
  cc.push(L.cracks.length);fc.push(f)
}
for(let i=1;i<cc.length;i++){assert(cc[i]>cc[i-1],'crack progression broken');assert(fc[i]>fc[i-1],'fork progression broken')}
if(failures===0)console.log('paramref independent validation: all passed')
else{console.error(failures+' failed');process.exit(1)}
