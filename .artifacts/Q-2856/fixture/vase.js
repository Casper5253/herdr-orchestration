import * as T from 'three'
import {PIECES,findPiece,paintUV} from './pieces.js'
import {profile} from './outline.js'

const V=T.Vector3
const PIECE_ROWS={
  ...Object.fromEntries(PIECES.filter(p=>p.row).map(p=>[p.route,p.row])),
  '02':{
    label:'Blue stripe', noun:'plate', hand:'Turn the plate so the long crack crosses the stripes, then close the breaks.', level:1, pattern:2, patternSeed:0,
    strips:2, width:14, length:12, baseCut:.06, wall:.0032, baseY:-.030,
    stops:[[0,0,0],[.10,.020,0],[.22,.036,0],[.40,.055,.0015],[.60,.068,.004],[.80,.075,.008],[.92,.080,.011],[1,.082,.014]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.018,waveFreq:5,wavePhase:2},
    slots:[[-.150,.040],[.145,.040],[0,-.105]],
    angles:[-45,40,15], radius:.0022, tolerance:2.8, ovalX:1.02, ovalZ:.94,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1101,cracks:3,forks:0,impactR:.48,impactDeg:205,baseDeg:0}
  },
  '06':{
    label:'Pebble dish', noun:'dish', hand:'Turn the low dish to seat the notch, then close the breaks around the gold.', level:1, pattern:6, patternSeed:0,
    strips:6, width:9, length:13, baseCut:.10, wall:.0034, baseY:-.032,
    stops:[[0,0,0],[.12,.022,0],[.28,.040,.0015],[.46,.056,.004],[.66,.066,.007],[.82,.072,.010],[.93,.076,.013],[1,.078,.017]],
    cuts:{base:.030,baseFreq:3,basePhase:.7,wave:.026,waveFreq:6,wavePhase:4},
    notch:{angle:.22,width:.6,depth:0,dip:.005,start:.95},
    slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
    angles:[-50,35,55,-25,40,-45,30], radius:.0021, tolerance:2.8, ovalX:1.10, ovalZ:.94,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1102,cracks:4,forks:1,impactR:.62,impactDeg:80,baseDeg:35}
  },
  '08':{
    label:'Rice bowl', noun:'bowl', hand:'Turn the bowl on its foot and line the long cracks back together.', level:2, pattern:8, patternSeed:0,
    strips:8, width:8, length:16, baseCut:.12, wall:.0032, baseY:-.050,
    stops:[[0,0,0],[.07,.022,0],[.12,.030,.001],[.16,.033,.010],[.20,.034,.022],[.30,.038,.028],[.48,.049,.038],[.68,.063,.051],[.85,.074,.067],[.95,.080,.083],[1,.083,.090]],
    cuts:{base:.028,baseFreq:4,basePhase:.3,wave:.022,waveFreq:8,wavePhase:3},
    slots:[[-.161,.076],[-.145,-.005],[-.141,-.09],[-.046,-.114],[.047,-.114],[.138,-.087],[.148,-.004],[.149,.079],[0,.108]],
    angles:[-50,35,55,-25,40,-45,30,-35,60], radius:.0021, tolerance:2.8, ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1103,cracks:5,forks:2,impactR:.72,impactDeg:310,baseDeg:70}
  }  ,
  '12':{
    label:'Poppy pot', noun:'pot', hand:'Turn the pot to the long crack, then close the drain-side breaks first.', level:2, pattern:12, patternSeed:0,
    strips:8, width:9, length:14, baseCut:.08, wall:.0030, baseY:-.032,
    stops:[[0,0,0],[.08,.020,0],[.18,.026,0],[.38,.032,.006],[.62,.038,.022],[.82,.043,.040],[.94,.047,.054],[1,.052,.062]],
    cuts:{base:.025,baseFreq:2,basePhase:.2,wave:.020,waveFreq:6,wavePhase:1},
    ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1104,cracks:6,forks:3,impactR:.55,impactDeg:140,baseDeg:20}
  },
  '14':{
    label:'River plate', noun:'plate', hand:'Turn the plate so the two waves meet, then close the long S-shaped break.', level:3, pattern:14, patternSeed:0,
    strips:4, width:12, length:12, baseCut:.06, wall:.0030, baseY:-.027,
    stops:[[0,0,0],[.10,.022,0],[.22,.042,0],[.42,.064,.002],[.62,.079,.006],[.80,.090,.010],[.92,.097,.014],[1,.101,.018]],
    cuts:{base:.020,baseFreq:3,basePhase:.5,wave:.022,waveFreq:7,wavePhase:2},
    rimWave:{freq:5,ampR:.032,ampY:.004,start:.72},
    ovalX:1.12, ovalZ:.92,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1105,cracks:7,forks:4,impactR:.38,impactDeg:25,baseDeg:50}
  },
  '17':{
    label:'Star bowl', noun:'bowl', hand:'Turn the bowl to each ridge and bring the five-sided rim back together.', level:3, pattern:17, patternSeed:0, palette:'b',
    strips:9, width:8, length:16, baseCut:.12, wall:.0032, baseY:-.045,
    stops:[[0,0,0],[.07,.020,0],[.12,.027,.002],[.20,.033,.010],[.34,.040,.026],[.52,.049,.044],[.70,.057,.064],[.86,.063,.082],[1,.068,.096]],
    cuts:{base:.022,baseFreq:2,basePhase:.6,wave:.020,waveFreq:7,wavePhase:3},
    facets:5, facetAmp:.85, facetStart:.25,
    ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1106,cracks:8,forks:5,impactR:.58,impactDeg:220,baseDeg:15}
  },
  '20':{
    label:'Shell dish', noun:'dish', hand:'Turn the fan plate along each groove and close the breaks from the rim inward.', level:4, pattern:20, patternSeed:0,
    strips:9, width:9, length:12, baseCut:.06, wall:.0030, baseY:-.028,
    stops:[[0,0,0],[.10,.022,0],[.22,.042,.002],[.42,.062,.006],[.62,.078,.012],[.80,.090,.020],[.92,.097,.028],[1,.103,.034]],
    cuts:{base:.020,baseFreq:3,basePhase:.3,wave:.024,waveFreq:6,wavePhase:1},
    rimWave:{freq:9,ampR:.025,ampY:.0035,start:.55},
    flutes:{count:9,depth:.0028,start:.38},
    ovalX:1.16, ovalZ:.90,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1107,cracks:9,forks:6,impactR:.44,impactDeg:330,baseDeg:40}
  },
  '24':{
    label:'Leaf bowl', noun:'bowl', hand:'Turn the bowl to the folded rim and follow the vein breaks down to the foot.', level:4, pattern:24, patternSeed:0, palette:'a',
    strips:9, width:9, length:16, baseCut:.12, wall:.0032, baseY:-.048,
    stops:[[0,0,0],[.07,.020,0],[.12,.028,.002],[.18,.034,.010],[.28,.041,.026],[.46,.050,.044],[.66,.059,.062],[.84,.066,.080],[.95,.071,.092],[1,.075,.099]],
    cuts:{base:.024,baseFreq:3,basePhase:.4,wave:.022,waveFreq:8,wavePhase:2},
    notch:{angle:-.95,width:.38,depth:.06,dip:.009,start:.72},
    ovalX:1.12, ovalZ:.90,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1108,cracks:10,forks:7,impactR:.58,impactDeg:110,baseDeg:60}
  },
  '25':{
    label:'Tall vase', noun:'vase', hand:'Turn the tall vase from a long seam to the short shoulder join.', level:5, pattern:25, patternSeed:0,
    strips:9, width:10, length:24, baseCut:.08, wall:.0032, baseY:-.060,
    stops:[[0,0,0],[.06,.018,0],[.12,.022,.002],[.22,.027,.010],[.38,.033,.032],[.55,.037,.066],[.72,.036,.102],[.84,.031,.130],[.92,.022,.150],[.97,.026,.164],[1,.034,.170]],
    cuts:{base:.018,baseFreq:2,basePhase:.3,wave:.020,waveFreq:9,wavePhase:3},
    ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1109,cracks:11,forks:8,impactR:.52,impactDeg:260,baseDeg:30}
  },
  '26':{
    label:'Lantern jar', noun:'jar', hand:'Roll the jar past the wide belly and close the mouth-side breaks first.', level:5, pattern:26, patternSeed:0, palette:'a',
    strips:9, width:10, length:18, baseCut:.10, wall:.0032, baseY:-.042,
    stops:[[0,0,0],[.08,.022,0],[.16,.027,.004],[.30,.046,.020],[.48,.060,.048],[.62,.060,.072],[.76,.050,.096],[.86,.038,.112],[.94,.030,.120],[1,.034,.124]],
    cuts:{base:.020,baseFreq:4,basePhase:.7,wave:.022,waveFreq:8,wavePhase:3},
    ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1110,cracks:12,forks:9,impactR:.56,impactDeg:45,baseDeg:65}
  },
  '31':{
    label:'Heron dish', noun:'dish', hand:'Turn the stand to line up the stem, then seat the wide plate on its foot.', level:6, pattern:31, patternSeed:0,
    strips:9, width:10, length:22, baseCut:.10, wall:.0034, baseY:-.052,
    stops:[[0,0,0],[.08,.040,0],[.16,.039,.005],[.28,.034,.016],[.40,.037,.026],[.54,.054,.036],[.70,.080,.045],[.86,.100,.054],[.95,.107,.061],[1,.110,.068]],
    cuts:{base:.022,baseFreq:6,basePhase:.4,wave:.020,waveFreq:10,wavePhase:2},
    ovalX:1.08, ovalZ:1.0,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1111,cracks:13,forks:10,impactR:.56,impactDeg:170,baseDeg:10}
  },
  '34':{
    label:'Incense jar', noun:'jar', hand:'Turn the burner to the lid seam, then close the breaks around the lattice.', level:6, pattern:34, patternSeed:0, palette:'a',
    strips:9, width:10, length:18, baseCut:.10, wall:.0032, baseY:-.042,
    stops:[[0,0,0],[.08,.024,0],[.16,.034,.004],[.28,.050,.018],[.44,.062,.040],[.58,.063,.062],[.72,.055,.083],[.82,.046,.098],[.90,.043,.108],[.96,.039,.114],[1,.034,.118]],
    cuts:{base:.022,baseFreq:4,basePhase:.5,wave:.024,waveFreq:8,wavePhase:1},
    ovalX:1, ovalZ:1,
    gold:{width:1.875,lip:0,foot:1},
    fracture:{seed:1112,cracks:14,forks:11,impactR:.58,impactDeg:285,baseDeg:45}
  }
};
const TAU=Math.PI*2
for(const row of Object.values(PIECE_ROWS)){
  if(!row.slots)row.slots=Array.from({length:row.strips+1},(_,i)=>[+(.9*Math.cos(i/row.strips*TAU)).toFixed(4),+(.9*Math.sin(i/row.strips*TAU)).toFixed(4)])
  if(!row.angles)row.angles=Array.from({length:row.strips+1},(_,i)=>Math.round((i*37)%360-180))
  if(row.radius==null)row.radius=.002
  if(row.tolerance==null)row.tolerance=3
}
const sector=strips=>Math.PI*2/strips
function surface(shape,a,u){
  let [r,y]=profile(shape,u)
  if(shape.notch){
    const {angle=.2,width=.4,depth=.18,dip=.006,start=.55}=shape.notch
    const d=Math.atan2(Math.sin(a-angle),Math.cos(a-angle))
    const w=Math.exp(-(d*d)/(width*width))*T.MathUtils.smoothstep(u,start,1)
    r*=1-depth*w
    y-=dip*w
  }
  if(shape.facets){
    const seg=Math.PI*2/shape.facets
    let d=((a+(shape.facetRot??0))%seg+seg)%seg-seg/2
    const scale=Math.cos(Math.PI/shape.facets)/Math.cos(d)
    r*=1+(scale-1)*(shape.facetAmp??.8)*T.MathUtils.smoothstep(u,shape.facetStart??.2,1)
  }
  if(shape.rimWave){
    const {freq=5,ampR=.02,ampY=.003,start=.75}=shape.rimWave
    const w=T.MathUtils.smoothstep(u,start,1),s=Math.sin(freq*a)
    r*=1+ampR*s*w
    y+=ampY*s*w
  }
  if(shape.flutes){
    const {count=9,depth=.003,start=.35}=shape.flutes
    y-=depth*(.5+.5*Math.cos(count*a))*T.MathUtils.smoothstep(u,start,1)
  }
  return new V(r*shape.ovalX*Math.sin(a),y,r*shape.ovalZ*Math.cos(a))
}
function sample(shape,column,row){
  const sectorAngle=sector(shape.strips)
  const sectorIndex=Math.floor(column/shape.width)
  const f=column%shape.width/shape.width,t=row/shape.length
  const cuts=shape.cuts??{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3}
  const cut=i=>{
    const a=sectorAngle*i
    return a+cuts.base*Math.sin(cuts.baseFreq*a+cuts.basePhase)*(1-t)+cuts.wave*Math.sin(Math.PI*t)*Math.sin(cuts.waveFreq*t+cuts.wavePhase*a)
  }
  const a=T.MathUtils.lerp(cut(sectorIndex),cut(sectorIndex+1),f)
  const u=T.MathUtils.lerp(shape.baseCut,1,t)
  const p=surface(shape,a,u)
  const da=surface(shape,a+.0001,u).sub(surface(shape,a-.0001,u))
  const u0=Math.max(0,u-.0001),u1=Math.min(1,u+.0001)
  const du=surface(shape,a,u1).sub(surface(shape,a,u0))
  const n=da.clone().cross(du).normalize()
  const top={p,n}
  const bottom={p:p.clone().addScaledVector(n,-shape.wall),n:n.clone().negate()}
  const rim=[]
  if(row===shape.length){
    const cap=du.clone().normalize()
    for(const part of [1/3,2/3])rim.push({p:p.clone().lerp(bottom.p,part),n:cap.clone()})
  }
  return {top,bottom,rim}
}
function shard(id,materials,paint){
  const positions=[],normals=[],uv=[],outline=[]
  let clayStart
  function triangle(a,b,c,clay=false,inside=false){
    const normal=clay?b.p.clone().sub(a.p).cross(c.p.clone().sub(a.p)).normalize():null
    if(clay)clayStart??=positions.length/3
    const glaze=!clay&&paint?.projection?[a,b,c].map(v=>paintUV(paint,v.p,inside)):null
    // Paint that runs around the wall continues past the edge of the image instead of racing back.
    if(glaze&&paint.wrap){
      const far=Math.max(...glaze.map(([u])=>u))
      for(const at of glaze)if(far-at[0]>.5)at[0]+=1
    }
    for(const [at,v] of [a,b,c].entries()){
      const {x,y,z}=v.p
      positions.push(x,y,z)
      normals.push(...(normal??v.n).toArray())
      if(clay)uv.push((x+z)*9,y*32)
      else if(v.uv)uv.push(...v.uv)
      else if(glaze)uv.push(...glaze[at])
      else uv.push(.9+x*2.35,.35+z*2.32)
    }
  }
  function quad(a,b,c,d,clay=false,inside=false){triangle(a,b,c,clay,inside);triangle(a,c,d,clay,inside)}
  function edge(a,b){
    outline.push(a.top.p)
    if(a.rim.length){
      const [r1,r2]=a.rim
      triangle(a.top,r1,b.top,true);triangle(r1,r2,b.top,true)
      triangle(r2,b.bottom,b.top,true);triangle(a.bottom,b.bottom,r2,true)
      return
    }
    if(b.rim.length){
      const [r1,r2]=b.rim
      triangle(b.bottom,r2,a.bottom,true);triangle(r2,r1,a.bottom,true)
      triangle(r1,a.top,a.bottom,true);triangle(b.top,a.top,r1,true)
      return
    }
    quad(a.top,a.bottom,b.bottom,b.top,true)
  }
  function build(){
    const g=new T.BufferGeometry()
    g.setAttribute('position',new T.Float32BufferAttribute(positions,3))
    g.setAttribute('normal',new T.Float32BufferAttribute(normals,3))
    g.setAttribute('uv',new T.Float32BufferAttribute(uv,2))
    g.addGroup(0,clayStart,0)
    g.addGroup(clayStart,g.attributes.position.count-clayStart,1)
    g.computeBoundingBox()
    const mesh=new T.Mesh(g,materials)
    mesh.name='Shard_'+String(id).padStart(2,'0')
    mesh.castShadow=mesh.receiveShadow=true
    g.boundingBox.getCenter(mesh.position)
    g.translate(-mesh.position.x,-mesh.position.y,-mesh.position.z)
    return mesh
  }
  return {triangle,quad,edge,build,outline}
}
// — attachments: a strap or turned part emitted into one shard as glaze —
function crSpline(pts,samples){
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
const sq=(v,e)=>Math.sign(v)*Math.abs(v)**e

// plane point (x radial, y height) at azimuth angle to world; matches surface()'s x=r sin a, z=r cos a
function planeToWorld(x,y,angle){
  return new V(Math.sin(angle)*x,y,Math.cos(angle)*x)
}

// sweep one closed rounded band along a smooth curve through path, in the
// vertical plane at angle round the axis. Returns vertices as {p,n,uv} rings.
function sweepStrap({path,angle=0,width=.015,thickness=.004},uv,stations=56,ring=16,wall){
  const build=extLen=>{
    const spine=crSpline(path,stations)
    // sink both ends along the end tangents, into the wall — adaptively when
    // wall radii are known, so no cap vertex crosses the inner surface
    const ext=(tip,next)=>{
      const dx=tip[0]-next[0],dy=tip[1]-next[1],len=Math.hypot(dx,dy)
      return [tip[0]+dx/len*extLen,tip[1]+dy/len*extLen]
    }
    spine.unshift(ext(spine[0],spine[1]))
    spine.push(ext(spine.at(-1),spine.at(-2)))
    return spine
  }
  // pick the deepest extension whose end rings still clear the inner wall
  let extLen=.0015
  if(wall){
    const radial=(x,y)=>planeToWorld(x,y,angle)
    const outX=Math.cos(angle),outZ=-Math.sin(angle)
    const capClear=(spine,end)=>{
      const i=end===0?0:spine.length-1
      const [sx,sy]=spine[i]
      const [nx,ny]=spine[end===0?1:spine.length-2]
      let tx=sx-nx,ty=sy-ny
      const tl=Math.hypot(tx,ty);tx/=tl;ty/=tl
      const qx=ty,qy=-tx
      const center=radial(sx,sy)
      for(let j=0;j<ring;j++){
        const th=j/ring*Math.PI*2
        const w=width/2*sq(Math.cos(th),.5),t=thickness/2*sq(Math.sin(th),.5)
        const p=center.clone().add(radial(sx+qx*w,sy+qy*w).sub(center)).add(new V(outX*t,0,outZ*t))
        const r=Math.hypot(p.x,p.z)
        const [inner,outer]=wall(p.y)
        if(r<inner+.0002||r>outer+.0004)return false
      }
      const rc=Math.hypot(center.x,center.z)
      const [ci,co]=wall(center.y)
      return rc>=ci+.0002&&rc<=co+.0004
    }
    extLen=0
    for(const tryLen of [.0015,.0012,.0009,.0006,.0003,0]){
      const spine=build(tryLen)
      if(capClear(spine,0)&&capClear(spine,1)){extLen=tryLen;break}
    }
  }
  const spine=build(extLen)
  const radial=(x,y)=>planeToWorld(x,y,angle)
  const outX=Math.cos(angle),outZ=-Math.sin(angle) // out-of-plane horizontal
  const rings=[]
  for(let i=0;i<spine.length;i++){
    const [sx,sy]=spine[i]
    const [nx,ny]=spine[Math.min(spine.length-1,i+1)]
    const [px,py]=spine[Math.max(0,i-1)]
    let tx=nx-px,ty=ny-py
    const tl=Math.hypot(tx,ty);tx/=tl;ty/=tl
    const qx=ty,qy=-tx // in-plane perpendicular — the strap width lies in the vertical plane
    const center=radial(sx,sy)
    // roots taper slightly into the wall, like a pulled clay strap
    const endD=Math.min(i,spine.length-1-i)/spine.length
    const taper=1-.18*Math.max(0,1-endD*18)
    const pts=[]
    for(let j=0;j<ring;j++){
      const th=j/ring*Math.PI*2
      const w=width/2*taper*sq(Math.cos(th),.5),t=thickness/2*taper*sq(Math.sin(th),.5)
      const inplane=radial(sx+qx*w,sy+qy*w).sub(center)
      const p=center.clone().add(inplane).add(new V(outX*t,0,outZ*t))
      pts.push({p,center})
    }
    rings.push(pts)
  }
  // smooth normals from the parametric grid, oriented away from the spine
  for(let i=0;i<rings.length;i++)for(let j=0;j<ring;j++){
    const cur=rings[i][j]
    const along=rings[Math.min(rings.length-1,i+1)][j].p.clone().sub(rings[Math.max(0,i-1)][j].p)
    const around=rings[i][(j+1)%ring].p.clone().sub(rings[i][(j-1+ring)%ring].p)
    const n=around.clone().cross(along).normalize()
    if(n.dot(cur.p.clone().sub(cur.center))<0)n.negate()
    cur.n=n
    if(uv)cur.uv=uv
  }
  return rings
}

function radiusAtHeight(shape,y){
  let best=0,bd=1e9
  for(let i=0;i<=400;i++){
    const [r,py]=profile(shape,i/400)
    const d=Math.abs(py-y)
    if(d<bd){bd=d;best=r}
  }
  return best
}
function emitStrap(part,strap,paint,colour,shape){
  const uv=paint?.projection?paintUV(paint,new V(colour?.x??0,colour?.y??0,colour?.z??0),false):null
  const wall=shape?y=>{
    const outer=radiusAtHeight(shape,y)*((shape.ovalX??1)+(shape.ovalZ??1))/2
    return [outer-shape.wall,outer]
  }:null
  const rings=sweepStrap(strap,uv,56,16,wall)
  const ring=rings[0].length
  for(let i=0;i<rings.length-1;i++)for(let j=0;j<ring;j++){
    const a=rings[i][j],b=rings[i][(j+1)%ring],c=rings[i+1][(j+1)%ring],d=rings[i+1][j]
    part.quad(a,b,c,d)
  }
  // cap both ends — they sink inside the wall, but the shard stays a closed solid.
  // flat cap normals on every cap vertex; winding matches the outward cap normal
  for(const [end,tip] of [[0,1],[rings.length-1,rings.length-2]]){
    const capN=rings[end][0].center.clone().sub(rings[tip][0].center).normalize()
    const flat=v=>({p:v.p,n:capN,uv})
    const centre={p:rings[end][0].center.clone(),n:capN,uv}
    for(let j=0;j<ring;j++){
      const a=flat(rings[end][j]),b=flat(rings[end][(j+1)%ring])
      if(end===0)part.triangle(centre,b,a)
      else part.triangle(centre,a,b)
    }
  }
  // the silhouette of the part joins the shard outline, strided
  for(let i=0;i<rings.length;i+=3)for(let j=0;j<ring;j+=2)part.outline.push(rings[i][j].p)
}

// a profile turned round the axis, closed on top — for knobs and lids
function emitTurn(part,turn,paint,colour){
  const uv=paint?.projection?paintUV(paint,new V(colour?.x??0,colour?.y??0,colour?.z??0),false):null
  const seg=32,rings=[]
  for(const [r,y] of turn){
    const pts=[]
    for(let j=0;j<seg;j++){
      const a=j/seg*Math.PI*2
      pts.push({p:new V(Math.sin(a)*r,y,Math.cos(a)*r)})
    }
    rings.push(pts)
  }
  for(let i=0;i<rings.length;i++)for(let j=0;j<seg;j++){
    const cur=rings[i][j]
    const along=rings[Math.min(rings.length-1,i+1)][j].p.clone().sub(rings[Math.max(0,i-1)][j].p)
    const around=rings[i][(j+1)%seg].p.clone().sub(rings[i][(j-1+seg)%seg].p)
    const n=around.clone().cross(along).normalize()
    if(n.dot(new V(cur.p.x,0,cur.p.z))<0)n.negate()
    cur.n=n
    if(uv)cur.uv=uv
  }
  for(let i=0;i<rings.length-1;i++)for(let j=0;j<seg;j++){
    const a=rings[i][j],b=rings[i][(j+1)%seg],c=rings[i+1][(j+1)%seg],d=rings[i+1][j]
    part.quad(a,b,c,d)
  }
  for(const end of [0,rings.length-1]){
    const y=rings[end][0].p.y
    const capN=new V(0,end?1:-1,0)
    const flat=v=>({p:v.p,n:capN,uv})
    const centre={p:new V(0,y,0),n:capN,uv}
    for(let j=0;j<seg;j++){
      const a=flat(rings[end][j]),b=flat(rings[end][(j+1)%seg])
      if(end===0)part.triangle(centre,b,a)
      else part.triangle(centre,a,b)
    }
  }
  for(let i=0;i<rings.length;i++)for(let j=0;j<seg;j+=2)part.outline.push(rings[i][j].p)
}

// A hollow tube for a spout: swept along a smooth curve through path, in the
// vertical plane at angle round the axis. radius [root,mouth] is the outside;
// wall is the tube thickness. Start the path inside the pot: every line along
// the tube begins where it leaves the wall, so a spout may stand at a slant.
function emitTube(part,tube,paint,colour,shape){
  const uv=paint?.projection?paintUV(paint,new V(colour?.x??0,colour?.y??0,colour?.z??0),false):null
  const {path,angle=0,radius=[.011,.006],wall:tw=.0016,solid=false}=tube
  const ring=28,stations=48
  const radialD=(x,y)=>new V(Math.sin(angle)*x,y,Math.cos(angle)*x)
  const o3=new V(Math.cos(angle),0,-Math.sin(angle)) // out-of-plane horizontal
  const spine=crSpline(path,96),last=spine.length-1
  const at=f=>{
    const s=Math.min(last-1e-9,f*last),i=Math.floor(s),t=s-i,a=spine[i],b=spine[i+1]
    const before=spine[Math.max(0,i-1)],after=spine[Math.min(last,i+2)]
    const tx=(b[0]-before[0])*(1-t)+(after[0]-a[0])*t,ty=(b[1]-before[1])*(1-t)+(after[1]-a[1])*t,l=Math.hypot(tx,ty)
    return {center:radialD(a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t),q3:radialD(ty/l,-tx/l),along:radialD(tx/l,ty/l)}
  }
  // a solid tube rounds its cap over the last few millimetres of spine arc
  let fCap=2
  if(solid){
    const cum=[0]
    for(let i=1;i<spine.length;i++)cum.push(cum[i-1]+Math.hypot(spine[i][0]-spine[i-1][0],spine[i][1]-spine[i-1][1]))
    const total=cum[last],capLen=Math.min(.004,total*.1)
    let idx=last
    while(idx>0&&total-cum[idx]<capLen)idx--
    fCap=idx/last
  }
  const taper=f=>{
    let out=radius[1]+(radius[0]-radius[1])*Math.max(0,1-f)**1.7
    if(f>fCap)out*=Math.cos((f-fCap)/(1-fCap)*Math.PI/2)
    return out
  }
  const point=(f,th,inside)=>{
    const {center,q3}=at(f),out=taper(f)
    const dir=q3.clone().multiplyScalar(Math.cos(th)).addScaledVector(o3,Math.sin(th))
    return {p:center.clone().addScaledVector(dir,inside?Math.max(out-tw,out*.4):out),n:inside?dir.negate():dir,uv,center}
  }
  // positive once the point has passed the middle of the pot wall
  const clear=q=>{
    if(!shape)return 1
    const oval=((shape.ovalX??1)+(shape.ovalZ??1))/2
    return Math.hypot(q.x,q.z)-(radiusAtHeight(shape,q.y)*oval-shape.wall*.5)
  }
  const leaves=(th,inside)=>{
    if(clear(point(0,th,inside).p)>=0)return 0
    let hi=0
    while(hi<1&&clear(point(hi,th,inside).p)<0)hi+=.01
    if(hi>=1)throw Error('the tube never leaves the pot')
    let lo=hi-.01
    for(let i=0;i<24;i++){const mid=(lo+hi)/2;if(clear(point(mid,th,inside).p)<0)lo=mid;else hi=mid}
    return hi
  }
  const surface=inside=>{
    const starts=Array.from({length:ring},(_,j)=>leaves(j/ring*Math.PI*2,inside))
    return Array.from({length:stations},(_,i)=>starts.map((start,j)=>point(start+(1-start)*i/(stations-1),j/ring*Math.PI*2,inside)))
  }
  const outer=surface(false),inner=solid?null:surface(true)
  const quadw=(a,b,c,d)=>{part.triangle(a,b,c);part.triangle(a,c,d)}
  // a solid tube drops its zero-radius final ring and closes with a fan instead
  const tipApex=solid?{p:at(1).center,n:at(1).along.clone(),uv}:null
  const rings=solid?outer.slice(0,-1):outer
  const ringCount=rings.length
  for(let i=0;i<ringCount-1;i++)for(let j=0;j<ring;j++){
    const k=(j+1)%ring
    quadw(rings[i][j],rings[i][k],rings[i+1][k],rings[i+1][j])
    if(inner)quadw(inner[i][k],inner[i][j],inner[i+1][j],inner[i+1][k])
  }
  if(solid){
    // rounded tip: fan from the last ring to the spine end
    const tipRing=rings[ringCount-1]
    for(let j=0;j<ring;j++){
      const k=(j+1)%ring
      part.triangle(tipRing[j],tipRing[k],tipApex)
    }
    // root cap: fan the first ring to its centroid, facing back into the wall
    const rootRing=rings[0]
    const cen=new V()
    for(const v of rootRing)cen.add(v.p)
    cen.multiplyScalar(1/ring)
    const backN=at(0).along.multiplyScalar(-1)
    const apex={p:cen,n:backN.clone(),uv}
    for(let j=0;j<ring;j++){
      const k=(j+1)%ring
      part.triangle({p:rootRing[k].p,n:backN,uv},{p:rootRing[j].p,n:backN,uv},apex)
    }
  }else{
    // mouth rim and root rim join outer to inner, so the tube is a closed solid
    for(const end of [0,stations-1]){
      const rimN=at(end?1:0).along.multiplyScalar(end?1:-1)
      const flat=v=>({p:v.p,n:rimN,uv})
      for(let j=0;j<ring;j++){
        const k=(j+1)%ring
        if(end)quadw(flat(outer[end][j]),flat(outer[end][k]),flat(inner[end][k]),flat(inner[end][j]))
        else quadw(flat(outer[end][k]),flat(outer[end][j]),flat(inner[end][j]),flat(inner[end][k]))
      }
    }
  }
  // the silhouette joins the shard outline, strided
  for(let i=0;i<rings.length;i+=3)for(let j=0;j<ring;j+=2)part.outline.push(rings[i][j].p)
  if(solid)for(let j=0;j<ring;j+=2)part.outline.push(tipApex.p)
}

function emitAttach(part,shardId,attach,paint,pieceName,strips,shape){
  for(const entry of attach??[]){
    if(!Number.isInteger(entry.shard)||entry.shard<1||entry.shard>strips+1)throw Error(pieceName+' attach shard '+entry.shard+' does not exist')
    if(entry.shard!==shardId)continue
    if(entry.strap){
      if(!entry.strap.path||entry.strap.path.length<3)throw Error(pieceName+' strap path needs at least 3 points')
      emitStrap(part,entry.strap,paint,entry.colour,shape)
    }
    if(entry.turn){
      if(!Array.isArray(entry.turn)||entry.turn.length<2)throw Error(pieceName+' turn profile needs at least 2 points')
      emitTurn(part,entry.turn,paint,entry.colour)
    }
    if(entry.tube){
      if(!entry.tube.path||entry.tube.path.length<3)throw Error(pieceName+' tube path needs at least 3 points')
      if(!Array.isArray(entry.tube.radius)||entry.tube.radius.length!==2)throw Error(pieceName+' tube radius needs [root,mouth]')
      emitTube(part,entry.tube,paint,entry.colour,shape)
    }
  }
}

const lip=c=>[c.top,...c.rim,c.bottom]
function petal(part,rows,width,length){
  const inner=rows[0],outer=rows.at(-1)
  for(let j=0;j<width;j++){
    for(let k=0;k<length;k++){
      const a=rows[k][j],b=rows[k+1][j],c=rows[k+1][j+1],d=rows[k][j+1]
      part.quad(a.top,d.top,c.top,b.top)
      part.quad(a.bottom,b.bottom,c.bottom,d.bottom,false,true)
    }
    const a=lip(outer[j]),b=lip(outer[j+1])
    for(let k=1;k<a.length;k++)part.quad(a[k-1],b[k-1],b[k],a[k])
  }
  for(let j=0;j<width;j++)part.edge(inner[j],inner[j+1])
  for(let k=0;k<length;k++)part.edge(rows[k][width],rows[k+1][width])
  for(let j=width;j>0;j--)part.outline.push(outer[j].top.p)
  for(let k=length;k>0;k--)part.edge(rows[k][0],rows[k-1][0])
}
function basecap(part,ring,baseY,wall){
  const top={p:new V(0,baseY,0),n:new V(0,-1,0)}
  const bottom={p:new V(0,baseY+wall,0),n:new V(0,1,0)}
  for(const [j,a] of ring.entries()){
    const b=ring[(j+1)%ring.length]
    part.triangle(top,b.top,a.top)
    part.triangle(bottom,a.bottom,b.bottom,false,true)
  }
  for(let j=ring.length;j>0;j--)part.edge(ring[j%ring.length],ring[j-1])
}
export function tallVase({Glaze,Clay,row='vase'}={}){
  const shape=typeof row==='string'?PIECE_ROWS[row]:row
  if(!shape)throw Error('unknown Kintsugi piece row '+row)
  const paint=findPiece(row)?.paint
  const attach=typeof row==='string'?findPiece(row)?.attach:row.attach
  const attachName=(typeof row==='string'?row:row.route??row.name??'custom')+' piece' 
  const {strips,width,length}=shape
  const sectorAngle=sector(strips)
  const bowl=new T.Group(),outlines=[],lines=[]
  const views=Array.from({length:Math.ceil(strips/2)},(_,i)=>({yaw:60+i*360/Math.ceil(strips/2),inside:false,cuts:[]}))
  const grid=Array.from({length:length+1},(_,k)=>Array.from({length:width*strips},(_,j)=>sample(shape,j,k)))
  if(shape.smoothShading){
    const base=grid.map(row=>row.map(c=>c.top.n.clone()))
    for(let k=0;k<grid.length;k++)for(let j=0;j<grid[k].length;j++){
      const n=new V(),cell=grid[k][j]
      const add=(weight,row)=>n.addScaledVector(base[row][j],weight)
      if(k===0){add(.5,k);add(.5,Math.min(1,grid.length-1))}
      else if(k===grid.length-1){add(.5,k);add(.5,grid.length-2)}
      else{add(.25,k-1);add(.5,k);add(.25,k+1)}
      n.normalize();cell.top.n.copy(n);cell.bottom.n.copy(n).negate()
    }
  }
  function seam(i,pair,path){
    const index=lines.length
    const front=path.map(c=>c.top)
    const back=path.map(c=>c.bottom)
    if(path[0].rim.length)back.unshift(path[0].top,...path[0].rim)
    lines.push(front,back)
    views[Math.floor(i/2)].cuts.push([pair,index,0,front.length-1,index+1])
  }
  for(let i=0;i<strips;i++){
    const rows=grid.map(row=>Array.from({length:width+1},(_,j)=>row[(i*width+j)%row.length]))
    const part=shard(i+1,[Glaze,Clay],paint)
    emitAttach(part,i+1,attach,paint,attachName,strips,shape)
    petal(part,rows,width,length)
    bowl.add(part.build())
    outlines.push(part.outline)
    seam(i,(i||strips)*10+i+1,rows.map(row=>row[0]).reverse())
    seam(i,(i+1)*10+strips+1,rows[0].slice().reverse())
  }
  const centre=shard(strips+1,[Glaze,Clay],paint)
  emitAttach(centre,strips+1,attach,paint,attachName,strips,shape)
  basecap(centre,grid[0],shape.baseY,shape.wall)
  bowl.add(centre.build())
  outlines.push(centre.outline)
  const rowId=typeof row==='string'?row:'custom'
  const reveal={pitch:-.2,href:'?piece='+rowId,label:'Mend the '+(shape.noun??'piece')+' again'}
  return {bowl,seams:{lines,views,reveal,gold:shape.gold},fit:{layout:rowId,label:shape.label,slots:shape.slots,angles:shape.angles,outlines,radius:shape.radius,tolerance:shape.tolerance},row:shape}
}
export {PIECE_ROWS,profile as profileAt,surface as surfacePoint,sweepStrap,radiusAtHeight}
