import assert from 'node:assert/strict'
import * as T from 'three'
import {PIECES,findPiece,buildPiece,paintMap} from './pieces.js'
import {pieceFromHash,hashFromPieceHref} from './mend-page.js'
import {PLAYABLE_PIECES} from './shelf.js'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {FBXLoader} from 'three/addons/loaders/FBXLoader.js'
import {Group} from 'three'
import {metal} from './metal.js'

function load(name){
  const b=readFileSync('public/'+name)
  return new FBXLoader().parse(b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength),'')
}
// PIECE_ROW=<route> checks one piece without the big game assets, for a seat that has only the code.
const only=process.env.PIECE_ROW
const asset=name=>only?Buffer.alloc(0):readFileSync('public/'+name)
const joins=only?null:JSON.parse(readFileSync('public/joins.json','utf8'))
globalThis.fetch=async url=>{
  if(url!=='/joins.json')throw Error(url)
  return {json:()=>joins}
}
function digest(...parts){
  const hash=createHash('sha256')
  for(const part of parts)hash.update(ArrayBuffer.isView(part)?part:JSON.stringify(part))
  return hash.digest('hex')
}
async function capture({bowl,seams,fit},pixels,projection){
  const mesh=[]
  bowl.updateMatrixWorld(true)
  bowl.traverse(m=>{
    if(!m.isMesh)return
    const g=m.geometry
    mesh.push(m.name,m.matrixWorld.elements,g.groups,g.index?.array??null)
    for(const key of Object.keys(g.attributes).sort())mesh.push(key,g.attributes[key].array)
  })
  const zones=await metal(new Group(),seams)
  const scores=zones.map(z=>({
    cells:z.cells.length,lines:z.paintLines.map(l=>[l.main.length,l.branches.length,l.length]),
    targets:[0,.5,1].map(t=>z.fit(Array(fit?.slots.length??7).fill(t)))
  }))
  for(const zone of scores)assert.ok(zone.targets.every(Number.isFinite),'invalid score target, check the seam pair numbers')
  const fitGeometry=fit?Object.fromEntries(Object.entries(fit).filter(([key])=>key!=='layout')):null
  return [digest(...mesh),digest(pixels,projection,asset('pits.jpg')),digest(fitGeometry,seams??joins,scores)]
}

// Captured from 382da14 before extracting the four definitions. In order,
// mesh buffers and transforms, glaze and bump bytes, fit and gold targets.
const golden={
  "bowl": [
    "f90625459be3c77e9db6da901f8d6cbce1d3b66cf1082ebf441a98ab7da5faeb",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "f447a3a1fc7cd42e7a52a28831c27b2284f0809f8adcf8958c305fef155f21aa"
  ],
  "vase": [
    "5bc76254550de5f76c01b37c252dec6bfe72abd531dbcb9c6286584563d34274",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "02cfff96632e29196cc2716fef9a39d5895e85f94a6bb082fd63d7a0ea08489d"
  ],
  "honey-dip": [
    "f3f1bac92f5affe9060f13353a4b01809f265328141e72e98545f28f82676d37",
    "c39327f2d81c05f32bb8f4ca90364565ce6b880d99815e2084ee3866ea363324",
    "674e4a82189392b1beb6e032fced702796331c32f429cae9d0650c1d74a12771"
  ],
  "plum": [
    "43e055e0a83ff25cbf01001a06e2c78a392a28e655110f8ef75d1860cb57aa5c",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "3aa56417a9ccaaeacc848a4e22d9472713e8ea8c71aff8bf998d71b6e280435d"
  ]
}

assert.deepEqual(PLAYABLE_PIECES.map(p=>p.route),PIECES.map(p=>p.route))
for(const piece of PIECES.filter(piece=>!only||piece.route===only)){
  const {route,hash,order,label,row,paint,attach}=piece
  assert.ok(label&&Number.isFinite(order),route+' label and order')
  assert.equal(pieceFromHash('#'+hash),piece)
  assert.equal(findPiece(route),piece)
  assert.equal(hashFromPieceHref('?piece='+route),'#'+hash)
  const model=piece.asset?load(piece.asset(true)):undefined
  const built=await buildPiece(piece,{},model)
  if(attach){
    for(const entry of attach){
      const target=built.bowl.children[entry.shard-1]
      const g=target.geometry
      const glazeTris=g.groups[0].count/3
      // negative control: the same piece without the attachment must fall short on exactly this shard
      // the route lookup would re-resolve attach, so the control builds the bare row object directly
      const {tallVase}=await import('./vase.js')
      const bare=tallVase({row:{...row,attach:attach.filter(x=>x!==entry)}})
      const bareTris=bare.bowl.children[entry.shard-1].geometry.groups[0].count/3
      assert.ok(glazeTris>bareTris,route+' shard '+entry.shard+' carries the part as glaze')
      for(const [k,other] of built.bowl.children.entries()){
        if(k===entry.shard-1)continue
        assert.equal(other.geometry.groups[0].count,bare.bowl.children[k].geometry.groups[0].count,route+' only shard '+entry.shard+' grows')
      }
      if(entry.strap){
        // normals point away from the strap spine, bounds match the path within 1 mm, ends inside the wall
        const pos=g.attributes.position,nor=g.attributes.normal
        const path=entry.strap.path
        const {sweepStrap}=await import('./vase.js')
        const spine=sweepStrap(entry.strap,null)
        // world-space bounds of the glaze-only strap region: compare against path extremes
        const xs=path.map(([r])=>r),ys=path.map(([,h])=>h)
        const bb=new T.Box3()
        for(let i=0;i<g.groups[0].count-bareTris*3;i++){
          const p=new T.Vector3().fromBufferAttribute(pos,i).add(target.position)
          bb.expandByPoint(p)
          const n=new T.Vector3().fromBufferAttribute(nor,i)
          // outward = away from the dense spine centre at the nearest station
          let bestD=Infinity,away=null
          for(const ringPts of spine){
            const c0=ringPts[0].center
            const d=(p.x-c0.x)**2+(p.y-c0.y)**2+(p.z-c0.z)**2
            if(d<bestD){bestD=d;away=new T.Vector3(p.x-c0.x,p.y-c0.y,p.z-c0.z)}
          }
          if(away&&away.length()>.0005)assert.ok(n.dot(away.normalize())>0,route+' strap normals point outward')
        }
        const c=bb.getCenter(new T.Vector3()),size=bb.getSize(new T.Vector3())
        const spanR=Math.max(...xs)-Math.min(...xs),spanY=Math.max(...ys)-Math.min(...ys)
        const diag=Math.hypot(size.x,size.z)
        assert.ok(Math.abs(diag-spanR)<.001+entry.strap.thickness*2+.002,route+' strap radial bounds match path')
        assert.ok(Math.abs(size.y-spanY)<.001+entry.strap.width*2+.002,route+' strap height bounds match path')
        // each end lies inside the wall: endpoint radius between inner and outer surface at that height
        const {profileAt}=await import('./vase.js')
        // u is not linear in height: invert by sampling the profile
        const samples=Array.from({length:400},(_,k)=>profileAt(row,k/399))
        const radiusAtHeight=h=>{
          let best=0,bestD=Infinity
          for(const [r,y] of samples){const d=Math.abs(y-h);if(d<bestD){bestD=d;best=r}}
          return best
        }
        for(const [r,h] of [path[0],path.at(-1)]){
          const wallR=radiusAtHeight(h)
          const inner=wallR-row.wall*1.2
          assert.ok(r<wallR+.0005&&r>inner-.0005,route+' strap end sinks inside the wall')
        }
        // the actual emitted cap vertices, read from the mesh positions plus the
        // shard offset — never a second sweep. Emission contract: strap sides are
        // (stations-1)*ring quads, then ring triangles per cap, ring fixed at 16.
        const ringN=16
        const totalTris=glazeTris-bareTris
        const stations=(totalTris-2*ringN)/(ringN*2)+1
        assert.ok(Number.isInteger(stations),route+' strap emission layout resolves')
        const sideTris=(stations-1)*ringN*2
        const capVertex=(k)=>{
          const p=new T.Vector3().fromBufferAttribute(pos,k).add(target.position)
          const rad=Math.hypot(p.x,p.z)
          const outer=radiusAtHeight(p.y),inner=outer-row.wall
          assert.ok(rad>=inner&&rad<=outer,route+' cap vertex seats inside the wall at its own height')
        }
        for(let t=sideTris;t<sideTris+2*ringN;t++)for(let k=0;k<3;k++)capVertex(t*3+k)
        // exterior winding: triangle cross product agrees with the flat cap normal
        for(let t=sideTris;t<sideTris+2*ringN;t++){
          const i=t*3
          const a=new T.Vector3().fromBufferAttribute(pos,i),b=new T.Vector3().fromBufferAttribute(pos,i+1),cc=new T.Vector3().fromBufferAttribute(pos,i+2)
          const cross=b.clone().sub(a).cross(cc.clone().sub(a))
          const n=new T.Vector3().fromBufferAttribute(nor,i)
          assert.ok(cross.dot(n)>0,route+' strap cap winding matches the outward flat normal')
        }
        // supplied dimensions against the generated sweep to 1 mm, read from the
        // emitted mesh by the emission layout: quad (i,j) starts at vertex
        // (i*ring+j)*6, so opposite ring vertices of a middle station measure
        // the full width and thickness across the section
        const mid=Math.floor(stations/2)
        const rv=j=>new T.Vector3().fromBufferAttribute(pos,(mid*ringN+j)*6)
        assert.ok(Math.abs(rv(0).distanceTo(rv(ringN/2))-entry.strap.width)<.001,route+' strap width matches the sweep to 1 mm')
        assert.ok(Math.abs(rv(ringN/4).distanceTo(rv(ringN*3/4))-entry.strap.thickness)<.001,route+' strap thickness matches the sweep to 1 mm')
      }
      if(entry.tube&&entry.tube.solid){
        // solid tube regression: closed mesh, sound triangles, sheet diameters
        const pos=g.attributes.position,nor=g.attributes.normal
        const ringT=28
        const totalTris=glazeTris-bareTris
        const mv=k=>new T.Vector3().fromBufferAttribute(pos,k).add(target.position)
        const nv=totalTris*3
        // closed: every edge shared by exactly two triangles
        const edges=new Map()
        const key=v=>v.toArray().map(x=>Math.round(x*1e6)).join(',')
        let flipped=0,degenerate=0
        for(let j=0;j<nv;j+=3){
          const a=mv(j),b2=mv(j+1),c2=mv(j+2)
          const cross=b2.clone().sub(a).cross(c2.clone().sub(a))
          if(cross.length()<1e-12)degenerate++
          else{
            const n1=new T.Vector3().fromBufferAttribute(nor,j),n2=new T.Vector3().fromBufferAttribute(nor,j+1),n3=new T.Vector3().fromBufferAttribute(nor,j+2)
            if(cross.dot(n1.add(n2).add(n3))<0)flipped++
          }
          for(const [x,y] of [[a,b2],[b2,c2],[c2,a]]){
            const e=[key(x),key(y)].sort().join('|')
            edges.set(e,(edges.get(e)||0)+1)
          }
        }
        assert.equal(degenerate,0,route+' solid tube has no degenerate triangles')
        assert.equal(flipped,0,route+' solid tube has no flipped triangles')
        for(const count of edges.values())assert.equal(count,2,route+' solid tube is closed')
        // spine-relative diameters: root 24 mm, end 17 mm before the rounding
        const ang=entry.tube.angle??0
        const crSpline=(pts,samples)=>{
          const P=i=>pts[Math.max(0,Math.min(pts.length-1,i))]
          const out=[]
          const per=Math.max(6,Math.ceil(samples/(pts.length-1)))
          for(let s=0;s<pts.length-1;s++)for(let k=0;k<per;k++){
            const t=k/per,p0=P(s-1),p1=P(s),p2=P(s+1),p3=P(s+2)
            out.push([0,1].map(m=>.5*((2*p1[m])+(-p0[m]+p2[m])*t+(2*p0[m]-5*p1[m]+4*p2[m]-p3[m])*t*t+(-p0[m]+3*p1[m]-3*p2[m]+p3[m])*t*t*t)))
          }
          out.push([...pts.at(-1)])
          return out
        }
        const spine=crSpline(entry.tube.path,96).map(([x,h])=>new T.Vector3(Math.sin(ang)*x,h,Math.cos(ang)*x))
        const cum=[0]
        for(let i=1;i<spine.length;i++)cum.push(cum[i-1]+spine[i].distanceTo(spine[i-1]))
        const totalLen=cum[cum.length-1]
        const bandMax=new Map()
        for(let j=0;j<nv;j++){
          const v=mv(j)
          let best=1e9,bi=0
          for(let i=0;i<spine.length;i++){const d=v.distanceTo(spine[i]);if(d<best){best=d;bi=i}}
          const band=Math.round(cum[bi]/totalLen*20)/20
          bandMax.set(band,Math.max(bandMax.get(band)??0,best))
        }
        const diaAt=f=>2*(bandMax.get(f)??0)
        assert.ok(Math.abs(diaAt(0)-entry.tube.radius[0]*2)<.001,route+' solid root diameter matches the sheet to 1 mm')
        assert.ok(Math.abs(diaAt(.95)-entry.tube.radius[1]*2)<.001,route+' solid end diameter before rounding matches the sheet to 1 mm')
        // nothing inside the pot
        const {profileAt}=await import('./vase.js')
        const samples=Array.from({length:400},(_,k)=>profileAt(row,k/399))
        const radiusAtHeight=h=>{
          let best=0,bestD=Infinity
          for(const [r,y] of samples){const d=Math.abs(y-h);if(d<bestD){bestD=d;best=r}}
          return best
        }
        for(let i=0;i<nv;i++){
          const p=mv(i)
          const rad=Math.hypot(p.x,p.z)
          assert.ok(rad>=radiusAtHeight(p.y)-row.wall-.0002,route+' no solid surface inside the pot')
        }
        // older pieces byte identical: hollow tubes and straps unchanged
        const {tallVase:tv2}=await import('./vase.js')
        const crypto=await import('node:crypto')
        for(const [older,expect] of [['box-teapot','e6e3488f1c31a561'],['ribbon-mug','f9606fddcb2f84d1'],['snow-lid','75902cb039484509']]){
          const ob=tv2({row:older})
          const h=crypto.createHash('sha256')
          for(const c of ob.bowl.children)h.update(Buffer.from(c.geometry.attributes.position.array.buffer))
          assert.ok(h.digest('hex').startsWith(expect),older+' geometry byte identical')
        }
        // the silhouette expands exactly this shard's outline
        assert.ok(built.fit.outlines[entry.shard-1].length>bare.fit.outlines[entry.shard-1].length,route+' tube silhouette joins the outline')
        for(const [k,o] of built.fit.outlines.entries()){
          if(k===entry.shard-1)continue
          assert.equal(o.length,bare.fit.outlines[k].length,route+' only the tube shard outline grows')
        }
      }
      if(entry.tube&&!entry.tube.solid){
        // emission contract: ring 28, outer then inner quads, then root and mouth
        // rims — all read from the mesh positions plus the shard offset
        const pos=g.attributes.position,nor=g.attributes.normal
        const ringT=28
        const totalTris=glazeTris-bareTris
        const stations=(totalTris-ringT*4)/(ringT*4)+1
        assert.ok(Number.isInteger(stations),route+' tube emission layout resolves')
        const sideT=(stations-1)*ringT*2
        assert.equal(totalTris,2*sideT+ringT*4,route+' tube layout counts')
        const mv=k=>new T.Vector3().fromBufferAttribute(pos,k).add(target.position)
        const ml=k=>new T.Vector3().fromBufferAttribute(pos,k) // local, for distances
        // quads interleave per station pair: outer tri pair then inner tri pair
        const ov=(i,j)=>((i*ringT+j)*4)*3 // outer vertex layout
        const iv=(i,j)=>((i*ringT+j)*4+2)*3 // inner pair follows each outer pair
        // emitted dimensions: root and mouth outside diameters to 1 mm, read
        // from the rim blocks — rim vertex 0 of each quad is the outer ring point
        const rimV=(block,j)=>((block+j*2)*3)
        const rootBase=2*sideT,mouthBase=2*sideT+ringT*2
        assert.ok(ml(rimV(rootBase,0)).distanceTo(ml(rimV(rootBase,ringT/2)))>entry.tube.radius[1]*3,route+' the root spreads wider than the mouth')
        assert.ok(Math.abs(ml(rimV(mouthBase,0)).distanceTo(ml(rimV(mouthBase,ringT/2)))-entry.tube.radius[1]*2)<.001,route+' tube mouth diameter matches to 1 mm')
        // the mouth stays open: inner ring diameter matches radius minus wall
        const mouthIn=ml(rimV(mouthBase,0)+2).distanceTo(ml(rimV(mouthBase,ringT/2)+2))
        assert.ok(Math.abs(mouthIn-(entry.tube.radius[1]-entry.tube.wall)*2)<.001,route+' mouth opening matches the tube wall')
        assert.ok(mouthIn>.004,route+' mouth is visibly open')
        // exterior normals point away from the spine, interior normals into the
        // channel — ring centroids reconstructed purely from the mesh
        for(const i of [1,Math.floor(stations/2),stations-2]){
          const centroid=new T.Vector3(),innerCentroid=new T.Vector3()
          for(let j=0;j<ringT;j++){centroid.add(ml(ov(i,j)));innerCentroid.add(ml(iv(i,j)))}
          centroid.multiplyScalar(1/ringT);innerCentroid.multiplyScalar(1/ringT)
          for(let j=0;j<ringT;j++){
            const op=ml(ov(i,j)),no=new T.Vector3().fromBufferAttribute(nor,ov(i,j))
            assert.ok(no.dot(op.clone().sub(centroid).normalize())>.4,route+' exterior normals point outward')
            const ip=ml(iv(i,j)),ni=new T.Vector3().fromBufferAttribute(nor,iv(i,j))
            assert.ok(ni.dot(innerCentroid.clone().sub(ip).normalize())>.4,route+' interior normals point into the channel')
          }
        }
        // the inside of the pot: no tube vertex crosses the inner wall surface
        const {profileAt}=await import('./vase.js')
        const samples=Array.from({length:400},(_,k)=>profileAt(row,k/399))
        const radiusAtHeight=h=>{
          let best=0,bestD=Infinity
          for(const [r,y] of samples){const d=Math.abs(y-h);if(d<bestD){bestD=d;best=r}}
          return best
        }
        for(let i=0;i<(glazeTris-bareTris)*3;i++){
          const p=mv(i)
          const rad=Math.hypot(p.x,p.z)
          const outer=radiusAtHeight(p.y),inner=outer-row.wall
          assert.ok(rad>=inner-.0002,route+' no tube surface inside the pot')
        }
        // the root rim seats inside the wall: rim vertices between the surfaces
        for(let t=2*sideT;t<2*sideT+ringT*2;t++)for(let k=0;k<3;k++){
          const p=mv(t*3+k)
          const rad=Math.hypot(p.x,p.z)
          const outer=radiusAtHeight(p.y),inner=outer-row.wall
          assert.ok(rad>=inner&&rad<=outer+.0006,route+' root rim seats inside the wall')
        }
        // rim winding: cross product agrees with the flat rim normals
        for(let t=2*sideT;t<2*sideT+ringT*4;t++){
          const i=t*3
          const a=new T.Vector3().fromBufferAttribute(pos,i),b=new T.Vector3().fromBufferAttribute(pos,i+1),cc=new T.Vector3().fromBufferAttribute(pos,i+2)
          const cross=b.clone().sub(a).cross(cc.clone().sub(a))
          const n=new T.Vector3().fromBufferAttribute(nor,i)
          assert.ok(cross.dot(n)>0,route+' tube rim winding matches the flat normal')
        }
        // the silhouette expands exactly this shard's outline
        assert.ok(built.fit.outlines[entry.shard-1].length>bare.fit.outlines[entry.shard-1].length,route+' tube silhouette joins the outline')
        for(const [k,o] of built.fit.outlines.entries()){
          if(k===entry.shard-1)continue
          assert.equal(o.length,bare.fit.outlines[k].length,route+' only the tube shard outline grows')
        }
        // regression: every emitted tube triangle — both surfaces and both
        // rims — has strictly positive cross·normal and nonzero area. The
        // sweep must never fold; a double-sided material only hides a fold.
        for(let tt=0;tt<totalTris;tt++){
          const i=tt*3
          const a=new T.Vector3().fromBufferAttribute(pos,i),b=new T.Vector3().fromBufferAttribute(pos,i+1),cc=new T.Vector3().fromBufferAttribute(pos,i+2)
          const e1=b.clone().sub(a),e2=cc.clone().sub(a)
          const cross=e1.cross(e2)
          assert.ok(cross.length()>1e-12,route+' no degenerate tube triangles')
          const n=new T.Vector3().fromBufferAttribute(nor,i)
          assert.ok(cross.dot(n)>0,route+' no inverted tube triangles')
        }
        // the join stays clear of both seams: tube azimuths keep a margin from
        // the shard edge angles
        const sector=Math.PI*2/row.strips
        let worst=Infinity
        for(let i=0;i<(glazeTris-bareTris)*3;i++){
          const p=mv(i)
          const az=Math.atan2(p.x,p.z)
          const a0=(entry.shard-1)*sector,a1=entry.shard*sector
          const norm=((az%(Math.PI*2))+Math.PI*2)%(Math.PI*2)
          worst=Math.min(worst,norm-a0,a1-norm)
        }
        assert.ok(worst>.12,route+' tube join clear of both seams')
      }
    }
    console.log('PASS',route,'attachment on shard',attach[0].shard,'adds glaze and stays in bounds')
  }
  if(row){
    assert.equal(built.fit.slots.length,row.strips+1)
    assert.equal(built.fit.angles.length,row.strips+1)
    assert.equal(built.seams.reveal.href,'?piece='+route)
  }
  const map=paint&&paintMap(piece)
  if(map){
    assert.equal(map.pixels.length,map.width*map.height*4)
    if(paint.inside!==paint.outside)assert.equal(typeof paint.projection,'function',route+' face projection')
    for(const mesh of built.bowl.children){
      const g=mesh.geometry,uv=g.attributes.uv
      if(paint.projection)for(let i=0;i<g.groups[0].count;i++){
        assert.ok(uv.getX(i)>=0&&uv.getX(i)<=(paint.wrap?2:1)&&uv.getY(i)>=0&&uv.getY(i)<=1,route+' glaze UV')
      }
      // A triangle from one edge of the image to the other smears the whole painting across the wall.
      if(paint.projection&&mesh!==built.bowl.children.at(-1))for(let i=0;i<g.groups[0].count;i+=3){
        const u=[0,1,2].map(k=>uv.getX(i+k))
        assert.ok(Math.max(...u)-Math.min(...u)<.4,route+' paint wraps inside a triangle')
      }
    }
  }
  const actual=await capture(built,map?.pixels??asset('porcelain.jpg'),paint?.bounds?.(row)??null)
  if(golden[route])assert.deepEqual(actual,golden[route],route+' mesh, glaze, fit and scores')
  console.log('PASS',route,golden[route]?'unchanged':'built',...actual.map(h=>h.slice(0,12)))
  if(route==='pear-saucer')checkPear(built,map)
}
// a turn part builds from the documented bare array and winds outward
{
  const {tallVase}=await import('./vase.js')
  const mug=findPiece('ribbon-mug')
  if(mug){
    const ascending=tallVase({row:{...mug.row,attach:[{shard:2,turn:[[.009,.04],[.009,.05]]}]}})
    const bareT=tallVase({row:{...mug.row}})
    const shardT=ascending.bowl.children[1],bareShardT=bareT.bowl.children[1]
    const extra=shardT.geometry.groups[0].count/3-bareShardT.geometry.groups[0].count/3
    assert.ok(extra>0,'turn part adds glaze triangles on its shard')
    const seg=32,sideT=(2-1)*seg*2
    assert.equal(extra,sideT+2*seg,'turn emission layout resolves')
    const posT=shardT.geometry.attributes.position,norT=shardT.geometry.attributes.normal
    for(let t=sideT;t<sideT+2*seg;t++){
      const i=t*3
      const a=new T.Vector3().fromBufferAttribute(posT,i),b=new T.Vector3().fromBufferAttribute(posT,i+1),c=new T.Vector3().fromBufferAttribute(posT,i+2)
      const cross=b.clone().sub(a).cross(c.clone().sub(a))
      const n=new T.Vector3().fromBufferAttribute(norT,i)
      assert.ok(cross.dot(n)>0,'turn cap winding matches the outward flat normal')
      // flat cap normals: every cap vertex carries the same axis normal
      const nj=new T.Vector3().fromBufferAttribute(norT,i)
      assert.ok(Math.abs(Math.abs(nj.y)-1)<1e-6,'turn cap normals are flat')
    }
  }
}
// invalid attachments throw with the piece name
{
  const {tallVase}=await import('./vase.js')
  const mug=findPiece('ribbon-mug')
  if(mug){
    assert.throws(()=>tallVase({row:{...mug.row,route:'ribbon-mug',attach:[{shard:99,strap:{path:mug.attach[0].strap.path}}]}}),/ribbon-mug piece attach shard 99/, 'bad shard throws with the piece name')
    assert.throws(()=>tallVase({row:{...mug.row,route:'ribbon-mug',attach:[{shard:2,strap:{path:[[.04,.02],[.05,.03]]}}]}}),/ribbon-mug piece strap path needs at least 3 points/, 'short path throws')
  }
}
assert.ok(!only||findPiece(only),'no piece '+only)
for(const route of Object.keys(golden))assert.ok(findPiece(route))
assert.ok(findPiece('pear-saucer'))

function checkPear({bowl,seams},map){
  assert.equal(bowl.children.length,7)
  const cut=seams.lines[1].slice(3).map(v=>v.p)
  const rim=cut[0].z
  const pixel=(x,z,inside)=>{
    const u=.5+x/.134,v=(.5+z/.134+Number(inside))/2
    const i=Math.floor((1-v)*map.height)*map.width+Math.floor(u*map.width)
    return Array.from(map.pixels.slice(i*4,i*4+3))
  }
  function onCut(mm,inside=true){
    const z=rim-mm/1000
    const j=cut.findIndex(p=>p.z<=z)
    const a=cut[j-1],b=cut[j]
    return pixel(a.x+(b.x-a.x)*(z-a.z)/(b.z-a.z),z,inside)
  }
  assert.ok(onCut(5)[0]<120,'olive leaf touches cut zero')
  for(let mm=6;mm<12;mm+=.25)assert.ok(onCut(mm)[2]>180,'only gold makes the stalk')
  assert.ok(onCut(13)[2]<120,'pear neck reaches the stalk')
  assert.ok(onCut(24)[2]<120&&onCut(24,false)[2]>180,'fruit only on the inside')
  assert.ok(pixel(0,0,true)[2]>180,'cup seat stays clear')
  const {attributes:{uv}}=bowl.children.at(-1).geometry
  assert.ok(uv.getY(0)<.5&&uv.getY(3)>.5,'centre uses both faces of the map')
  console.log('PASS pear has seven shards and a bare 7 mm stalk on cut zero')
}
