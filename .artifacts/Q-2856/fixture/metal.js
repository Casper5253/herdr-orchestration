import * as T from 'three'
import {assetPath} from './asset-path.js'
import {paintLines} from './paint-lines.js'
import {surfaceOf} from './glaze-surface.js'


const V=T.Vector3
// Exterior cuts and the corresponding banks inside the bowl share a repair.
const views=[
  {yaw:-42,cuts:[[17,0,1,130],[12,1,187,317]]},
  {yaw:64,cuts:[[23,11,0,62,7,17],[24,15,0,31],[34,13,0,60,6],[35,10,0,76,8],[25,16,0,16,14]]},
  {yaw:133,cuts:[[45,2,0,143]]},
  {yaw:201,cuts:[[67,3,0,76],[56,5,49,102],[57,12,0,60,9]]},
  {yaw:0,inside:true,cuts:[[15,4,0,108]]}
]

function samples(line,start,end){
  const path=[{p:line[start].p}]
  for(let i=start+1;i<end;i++){
    if(line[i].p.distanceTo(path.at(-1).p)>.0026)path.push({p:line[i].p})
  }
  if(path.length>1&&path.at(-1).p.distanceTo(line[end].p)<.0015)path.pop()
  path.push({p:line[end].p})
  return path
}
function section(path){
  const points=path.map(row=>({p:new V().fromArray(row),n:new V().fromArray(row,3),gap:row[6]}))
  return points.map(({p,n,gap},i)=>{
    const pos=p.clone(),normal=n.clone()
    let count=1
    for(let k=Math.max(0,i-4);k<=Math.min(points.length-1,i+4);k++){
      const next=points[k]
      if(k===i||next.n.dot(n)<.72)continue
      const w=Math.exp(-next.p.distanceToSquared(p)/.000003)
      pos.addScaledVector(next.p,w)
      normal.addScaledVector(next.n,w)
      count+=w
    }
    return {p:pos.divideScalar(count),n:normal.normalize(),gap}
  })
}
// One bead of metal has no corners: fine rows between the measured ones, then a light rounding.
// The first and last row stay put, so branches still meet the main line.
const STEP=.0005,ROUND=.0004
const hash=i=>{const x=Math.sin(i*127.1+311.7)*43758.5453;return x-Math.floor(x)}
const wave=x=>{const i=Math.floor(x),f=x-i,t=f*f*(3-2*f);return (hash(i)*(1-t)+hash(i+1)*t)*2-1}
// Across the inlay: outer edge just under the glaze, a small bevel, then a nearly flat top.
const ACROSS=[-1,-.8,-.42,0,.42,.8,1],HEIGHT=[-.00005,.00009,.000135,.00015,.000135,.00009,-.00005]
function flowing(line,samples){
  const rows=[],owners=[]
  const at=i=>line[Math.max(0,Math.min(line.length-1,i))]
  for(let i=0;i<line.length;i++){
    rows.push({...line[i],p:line[i].p.clone(),n:line[i].n.clone(),widthPhase:line[i].widthPhase??i})
    owners.push(samples[i])
    if(i===line.length-1)break
    const a=line[i],b=line[i+1],length=a.p.distanceTo(b.p)
    const parts=Math.min(8,Math.ceil(length/STEP))
    for(let k=1;k<parts;k++){
      const t=k/parts
      const curve=(x,y,z,w)=>.5*(2*y+(z-x)*t+(2*x-5*y+4*z-w)*t*t+(3*y-x-3*z+w)*t*t*t)
      const p0=at(i-1).p,p3=at(i+2).p,mix=(x,y)=>x+(y-x)*t
      const smooth=p0.distanceTo(a.p)<length*2.5&&p3.distanceTo(b.p)<length*2.5
      rows.push({
        p:smooth?new V(curve(p0.x,a.p.x,b.p.x,p3.x),curve(p0.y,a.p.y,b.p.y,p3.y),curve(p0.z,a.p.z,b.p.z,p3.z)):a.p.clone().lerp(b.p,t),
        n:a.n.clone().lerp(b.n,t).normalize(),gap:mix(a.gap??0,b.gap??0),lift:mix(a.lift??1,b.lift??1),
        widthPhase:mix(a.widthPhase??i,b.widthPhase??i+1),widthFloor:mix(a.widthFloor??0,b.widthFloor??0)
      })
      owners.push(samples[t<.5?i:i+1])
    }
  }
  // Rounds about a millimetre, however close together the rows were measured.
  let total=0
  for(let i=1;i<rows.length;i++)total+=rows[i].p.distanceTo(rows[i-1].p)
  const passes=Math.max(2,Math.min(24,Math.round(2*(ROUND/(total/(rows.length-1)))**2)))
  for(let pass=0;pass<passes;pass++){
    const p=rows.map(row=>row.p.clone()),n=rows.map(row=>row.n.clone())
    for(let i=1;i<rows.length-1;i++){
      rows[i].p.addScaledVector(p[i-1],.5).addScaledVector(p[i+1],.5).multiplyScalar(.5)
      rows[i].n.addScaledVector(n[i-1],.5).addScaledVector(n[i+1],.5).normalize()
    }
  }
  return {rows,owners}
}
// Neutral window light and alternating bright and dark vertical reflection cards.
// Three finishes of the same inlay. Roughness spreads the light, strokes and powder break it up.
export const FINISHES={
  polished:{relief:1.6,roughHi:.15,roughVary:.12,strokes:.22,powder:.04,powderSize:.5},
  satin:{relief:1.4,roughHi:.30,roughVary:.18,strokes:.24,powder:.16,powderSize:.5},
  powder:{relief:1,roughHi:.40,roughVary:.12,strokes:.14,powder:1.1,powderSize:.42}
}
const GRAIN=`varying vec3 vGrain;
uniform float powder,powderSize,strokes,roughVary;
#define GRAINS 10000.
float speck(vec3 p){return fract(sin(dot(p,vec3(12.99,78.23,37.72)))*43758.55);}
float grain(vec3 p){
  vec3 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
  return mix(mix(mix(speck(i),speck(i+vec3(1,0,0)),f.x),mix(speck(i+vec3(0,1,0)),speck(i+vec3(1,1,0)),f.x),f.y),
    mix(mix(speck(i+vec3(0,0,1)),speck(i+vec3(1,0,1)),f.x),mix(speck(i+vec3(0,1,1)),speck(i+vec3(1,1,1)),f.x),f.y),f.z);
}
`
// `under` finds the glaze below a point with every shard seated. Shards already on the tray need one made earlier.
export async function metal(pivot,layout,under=surfaceOf(pivot)){
  const goldStyle={...FINISHES[layout?.gold?.finish??'satin'],...layout?.gold}
  const lipOf=y=>goldStyle.lip??T.MathUtils.smoothstep(y,.031,.037)
  const footOf=y=>goldStyle.foot??T.MathUtils.smoothstep(y,-.0292,-.023)
  const lines=layout?.lines??(await (await fetch(assetPath('joins.json'))).json()).map(section)
  // Three-way fractures end on separate banks. Extend each to the common centre.
  const ends=lines.flatMap(line=>[line[0],line.at(-1)])
  const centres=layout?[]:ends.map(a=>{
    const group=ends.filter(b=>b.p.distanceTo(a.p)<.0045)
    if(group.length<2)return null
    const p=new V(),n=new V()
    for(const b of group){p.add(b.p);n.add(b.n)}
    return {p:p.divideScalar(group.length),n:n.normalize(),gap:.0011}
  })
  return (layout?.views??views).map(({yaw,inside,cuts})=>{
    const ribbons=[],vertices=[],indices=[],normals=[],edges=[],sections=[],routes=[],alongs=[],seams=[]
    const infos=cuts.map(([pair,trace,start,end,...back])=>({pair,trace,start,end,back}))
    for(const info of infos){
      const route=samples(lines[info.trace],info.start,info.end)
      let carried=0
      route.forEach((point,i)=>{
        if(i)carried+=point.p.distanceTo(route[i-1].p)
        point.along=carried
      })
      routes.push({pair:info.pair,route})
    }
    const logical=paintLines(routes)
    for(const joined of logical){
      joined.main.forEach((cell,i)=>cell.along=joined.distances[i])
      for(const branch of joined.branches)branch.cells.forEach((cell,i)=>cell.along=branch.distances[i])
    }
    const dense=infos.map(info=>{
      const trace=lines[info.trace],lo=Math.min(info.start,info.end),hi=Math.max(info.start,info.end)
      const line=trace.slice(lo,hi+1),shift=centres[2*info.trace]?1:0
      if(lo===0&&centres[2*info.trace])line.unshift({...centres[2*info.trace],widthPhase:0})
      if(hi===trace.length-1&&centres[2*info.trace+1])line.push({...centres[2*info.trace+1],widthPhase:trace.length+shift})
      return line
    })
    const meets=logical.flatMap(joined=>joined.graph.connectors.map(c=>new V().fromArray(c.at)))
    const widthPhases=new WeakMap()
    for(const [lineIndex,line] of lines.entries()){
      const shift=centres[2*lineIndex]?1:0
      for(const [index,row] of line.entries())if(!widthPhases.has(row))widthPhases.set(row,index+shift)
    }
    const naturalWidth=(point,phase)=>(.00088+.00014*Math.sin(phase*.17)+.00011*Math.cos(phase*.097)+(point.gap??0)*.35+.00012*lipOf(point.p.y))*(.28+.72*footOf(point.p.y))*(goldStyle.width??1)
    function emitRibbon(measuredLine,sampleCells,seam,measured=false,rowSamples=null){
      if(measuredLine.length<2||!sampleCells.length)return
      const nearest=measuredLine.map(({p},i)=>rowSamples?.[i]??sampleCells.reduce((a,b)=>a.p.distanceToSquared(p)<b.p.distanceToSquared(p)?a:b))
      const {rows:line,owners}=flowing(measuredLine,nearest)
      ribbons.push({rows:line.length,measured:measuredLine.length})
      let measuredLength=0
      for(let i=1;i<line.length;i++)measuredLength+=line[i].p.distanceTo(line[i-1].p)
      const logicalLength=Math.max(...sampleCells.map(cell=>cell.along??0))
      const alongScale=measured&&measuredLength?logicalLength/measuredLength:1
      let prev,along=0
      const laid=[],rowsOut=[],firstVertex=vertices.length/3
      let whole=0
      for(let i=1;i<line.length;i++)whole+=line[i].p.distanceTo(line[i-1].p)
      for(let i=0;i<line.length;i++){
        const {p,n,gap=0,lift=1}=line[i]
        if(i)along+=p.distanceTo(line[i-1].p)
        let tangent
        for(let span=5;span;span--){
          tangent=line[Math.min(i+span,line.length-1)].p.clone().sub(line[Math.max(i-span,0)].p)
          if(tangent.lengthSq()>1e-12)break
        }
        const side=tangent.cross(n)
        if(side.lengthSq()<1e-12&&prev)side.copy(prev)
        else side.normalize()
        const negated=!!prev&&side.dot(prev)<0
        if(negated)side.negate()
        prev=side
        const lip=lipOf(p.y)
        const foot=footOf(p.y)
        const phase=line[i].widthPhase??i
        let widthFloor=0
        for(let k=Math.max(0,i-4);k<=Math.min(line.length-1,i+4);k++){
          const weight=1-Math.abs(k-i)/5
          widthFloor=Math.max(widthFloor,(line[k].widthFloor??0)*weight)
        }
        const width=Math.max(naturalWidth(line[i],phase),widthFloor)
        const base=vertices.length/3
        const sample=owners[i]
        sections.push({sample,base})
        // Where cracks meet the metal pools: a little wider, and without a lacquer edge across the join.
        const apart=T.MathUtils.smoothstep(Math.min(1,...meets.map(m=>m.distanceTo(p))),.0006,.0026),pool=1+.38*(1-apart)
        const mm=along*1000,key=seam*37.7+ribbons.length*11.3
        // Strips that share an end, as over a rim, reach it with the same width on both banks.
        const free=T.MathUtils.smoothstep(Math.min(along,whole-along),.0002,.004)
        const swell=.94+.24*wave(mm*.11+key)+.10*wave(mm*.36+key*2)
        const banks=[-1,1].map(s=>width*pool*T.MathUtils.lerp(.94,Math.max(.42,swell+.11*wave(mm*.5+key*3+s*51)+.035*wave(mm*1.3+key*5+s*77)),free))
        const rise=(goldStyle.relief??1)*(1+.45*free*wave(mm*.3+key*4))
        const found=ACROSS.map(u=>{const at=p.clone().addScaledVector(side,u*(u<0?banks[0]:banks[1]));return {at,hit:under(at,n)}})
        found.forEach((f,j)=>{
          if(f.hit)return
          let l=j,h=j;while(l>=0&&!found[l].hit)l--;while(h<=6&&!found[h].hit)h++
          const lo=found[l]?.hit??found[h]?.hit,hi=found[h]?.hit??lo
          f.fill=lo?{height:(lo.height+hi.height)/2,n:lo.n.clone().add(hi.n).normalize()}:{height:0,n:n.clone()}
        })
        laid.push(found.map(f=>f.hit??f.fill))
        rowsOut.push({p,n,side,banks,rise,lift})
        for(let j=0;j<=6;j++){
          const u=ACROSS[j]
          vertices.push(0,0,0);normals.push(0,0,0)
          edges.push(u*(.55+.45*apart))
          alongs.push(measured?along*alongScale:(sample.along??0))
          seams.push(seam)
          if(i&&j){
            const a=base+j
            if(negated)indices.push(a-8,a-1,a,a-8,a,a-7)
            else indices.push(a-8,a,a-1,a-8,a-7,a)
          }
        }
      }
      rowsOut.forEach((row,i)=>{
        for(let j=0;j<=6;j++){
          // A short average along the line keeps facets of the glaze out of the gold.
          let height=0,weight=0;const normal=new V()
          for(let k=-2;k<=2;k++){const near=laid[i+k]?.[j];if(!near||rowsOut[i+k].n.dot(row.n)<.9)continue;const w=3-Math.abs(k);height+=near.height*w;weight+=w;normal.addScaledVector(near.n,w)}
          normal.normalize();height=Math.max(height/weight,laid[i][j].height-.00002)
          const u=ACROSS[j],v=row.p.clone().addScaledVector(row.side,u*(u<0?row.banks[0]:row.banks[1])).addScaledVector(row.n,height).addScaledVector(normal,(HEIGHT[j]>0?HEIGHT[j]*row.rise:HEIGHT[j])+.00007)
          const tilt=[-.72,-.42,-.1,0,.1,.42,.72][j],slope=normal.clone().multiplyScalar(Math.sqrt(1-tilt*tilt)).addScaledVector(row.side,tilt).normalize()
          const at=(firstVertex+i*7+j)*3
          v.toArray(vertices,at);slope.toArray(normals,at)
        }
      })
    }
    function joinedRibbon(joined,denseSet=dense){
      const connectorCache=new Map()
      const connectorPoint=node=>{
        if(connectorCache.has(node))return connectorCache.get(node)
        const connector=joined.graph.connectors.find(item=>item.node===node)
        if(!connector)return null
        const center=new V(),normal=new V()
        let gap=0,lift=0
        for(const end of connector.ends){
          const segment=denseSet[end.route]
          const point=end.end==='start'?segment[0]:segment.at(-1)
          center.add(point.p)
          normal.add(point.n)
          gap+=point.gap??0
          lift+=point.lift??1
        }
        const count=connector.ends.length||1
        const point={p:center.divideScalar(count),n:normal.normalize(),gap:gap/count,lift:lift/count}
        point.widthFloor=Math.max(...connector.ends.map(end=>{
          const segment=denseSet[end.route],endPoint=end.end==='start'?segment[0]:segment.at(-1)
          return naturalWidth(endPoint,widthPhases.get(endPoint)??endPoint.widthPhase??0)
        }))
        connectorCache.set(node,point)
        return point
      }
      const oriented=(step,joinStart=true,joinEnd=true)=>{
        const source=denseSet[step.route].map(point=>({...point,widthPhase:widthPhases.get(point)??point.widthPhase}))
        if(step.direction<0)source.reverse()
        const first=joinStart&&connectorPoint(step.from),last=joinEnd&&connectorPoint(step.to)
        const firstPhase=source[0].widthPhase,lastPhase=source.at(-1).widthPhase
        if(first){
          if(first.p.distanceToSquared(source[0].p)>1e-12)source.unshift({...first,widthPhase:firstPhase})
          else source[0]={...source[0],widthFloor:Math.max(source[0].widthFloor??0,first.widthFloor??0)}
        }
        if(last){
          if(last.p.distanceToSquared(source[source.length-1].p)>1e-12)source.push({...last,widthPhase:lastPhase})
          else source[source.length-1]={...source.at(-1),widthFloor:Math.max(source.at(-1).widthFloor??0,last.widthFloor??0)}
        }
        return source
      }
      const samplesFor=(step,part)=>{
        const source=routes[step.route].route
        const cells=step.direction>0?source:source.slice().reverse()
        return part.map(point=>cells.reduce((a,b)=>a.p.distanceToSquared(point.p)<b.p.distanceToSquared(point.p)?a:b))
      }
      const sequence=[],rowSamples=[]
      for(const step of joined.graphLine.longest.path){
        const part=oriented(step),partSamples=samplesFor(step,part)
        if(sequence.length&&part.length&&part[0].p.distanceToSquared(sequence.at(-1).p)<1e-12){part.shift();partSamples.shift()}
        sequence.push(...part)
        rowSamples.push(...partSamples)
      }
      return {sequence,rowSamples,oriented,samplesFor,connectorPoint}
    }
    const unifiedBacks=infos.length>0&&infos.every(info=>info.back.length===1)
    const backDense=unifiedBacks?infos.map(info=>lines[info.back[0]].slice()):null
    const backEmissions=[]
    const branchStep=(joined,branch)=>{
      const edge=joined.graph.edges[branch.route]
      const forward=edge.from===branch.junction
      return branch.junction==null?{route:branch.route,from:edge.from,to:edge.to,direction:1}
        :{route:branch.route,from:branch.junction,to:forward?edge.to:edge.from,direction:forward?1:-1}
    }
    const seamForRoute=new Map()
    let seamCount=0
    for(const joined of logical){
      const mainSeam=seamCount++
      joined.seam=mainSeam
      for(const step of joined.graphLine.longest.path)seamForRoute.set(step.route,mainSeam)
      const ribbon=joinedRibbon(joined)
      if(unifiedBacks)backEmissions.push({joined,ribbon:joinedRibbon(joined,backDense),mainSeam})
      if(joined.graphLine.longest.path.length===1&&!joined.branches.length){
        const step=joined.graphLine.longest.path[0],info=infos[step.route]
        const line=lines[info.trace].slice()
        if(centres[2*info.trace])line.unshift(centres[2*info.trace])
        if(centres[2*info.trace+1])line.push(centres[2*info.trace+1])
        emitRibbon(line,joined.main,mainSeam)
      }else emitRibbon(ribbon.sequence,joined.main,mainSeam,true,ribbon.rowSamples)
      for(const branch of joined.branches){
        const step=branchStep(joined,branch)
        const part=ribbon.oriented(step,branch.junction!=null,branch.junction!=null)
        const branchSeam=seamCount++
        seamForRoute.set(branch.route,branchSeam)
        emitRibbon(part,branch.cells,branchSeam,true,ribbon.samplesFor(step,part))
      }
    }
    for(const {joined,ribbon,mainSeam} of backEmissions){
      emitRibbon(ribbon.sequence,joined.main,mainSeam,true,ribbon.rowSamples)
      for(const branch of joined.branches){
        const step=branchStep(joined,branch)
        const part=ribbon.oriented(step,branch.junction!=null,branch.junction!=null)
        emitRibbon(part,branch.cells,seamForRoute.get(branch.route),true,ribbon.samplesFor(step,part))
      }
    }
    if(!unifiedBacks)infos.forEach((info,routeIndex)=>{
      const seam=seamForRoute.get(routeIndex)??routeIndex
      for(const id of info.back){
        const line=lines[id].slice()
        if(centres[2*id])line.unshift(centres[2*id])
        if(centres[2*id+1])line.push(centres[2*id+1])
        emitRibbon(line,routes[routeIndex].route,seam)
      }
    })
    for(let i=0;i<indices.length;i+=3){
      const ia=indices[i],ib=indices[i+1],ic=indices[i+2]
      const ux=vertices[ib*3]-vertices[ia*3],uy=vertices[ib*3+1]-vertices[ia*3+1],uz=vertices[ib*3+2]-vertices[ia*3+2]
      const vx=vertices[ic*3]-vertices[ia*3],vy=vertices[ic*3+1]-vertices[ia*3+1],vz=vertices[ic*3+2]-vertices[ia*3+2]
      const fx=uy*vz-uz*vy,fy=uz*vx-ux*vz,fz=ux*vy-uy*vx
      const nx=normals[ia*3]+normals[ib*3]+normals[ic*3]
      const ny=normals[ia*3+1]+normals[ib*3+1]+normals[ic*3+1]
      const nz=normals[ia*3+2]+normals[ib*3+2]+normals[ic*3+2]
      if(fx*nx+fy*ny+fz*nz<0){indices[i+1]=ic;indices[i+2]=ib}
    }
    const g=new T.BufferGeometry()
    const coat=new T.BufferAttribute(new Float32Array(edges.length),1)
    g.setAttribute('position',new T.Float32BufferAttribute(vertices,3))
    g.setAttribute('coat',coat)
    g.setAttribute('bank',new T.Float32BufferAttribute(edges,1))
    g.setAttribute('along',new T.Float32BufferAttribute(alongs,1))
    g.setAttribute('seam',new T.Float32BufferAttribute(seams,1))
    g.setIndex(indices)
    g.setAttribute('normal',new T.Float32BufferAttribute(normals,3))
    const level={value:0},lustre={value:1},warn={value:0}
    const goldTint={value:new T.Color(...(goldStyle.tint??[1,.73,.30]))}
    const metalLo={value:goldStyle.metalLo??.55},metalHi={value:goldStyle.metalHi??1},roughLo={value:goldStyle.roughLo??.76},roughHi={value:goldStyle.roughHi??.2},goldGlow={value:goldStyle.glow??0}
    const glint={on:{value:0},seam:{value:-1},from:{value:0},to:{value:0},t:{value:0},start:0}
    const material=new T.MeshStandardMaterial({side:T.DoubleSide})
    material.onBeforeCompile=shader=>{
      shader.uniforms.level=level
      for(const [name,value] of Object.entries({powder:goldStyle.powder,powderSize:goldStyle.powderSize,strokes:goldStyle.strokes,roughVary:goldStyle.roughVary}))shader.uniforms[name]={value}
      shader.uniforms.lustre=lustre
      shader.uniforms.warn=warn
      shader.uniforms.goldTint=goldTint
      shader.uniforms.metalLo=metalLo
      shader.uniforms.metalHi=metalHi
      shader.uniforms.roughLo=roughLo
      shader.uniforms.roughHi=roughHi
      shader.uniforms.goldGlow=goldGlow
      shader.uniforms.glintOn=glint.on
      shader.uniforms.glintSeam=glint.seam
      shader.uniforms.glintFrom=glint.from
      shader.uniforms.glintTo=glint.to
      shader.uniforms.glintT=glint.t
      shader.vertexShader='attribute float coat,bank,along,seam;uniform float level; varying float edge,state,vAlong,vSeam;varying vec3 vGrain;\n'+shader.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\nvGrain=position;state=coat;edge=bank;vAlong=along;vSeam=seam;transformed-=normal*.00012*(1.-bank*bank)*(1.-min(level,1.));')
      shader.fragmentShader=GRAIN+'varying float state,edge,vAlong,vSeam;uniform float level,lustre,warn,metalLo,metalHi,roughLo,roughHi,goldGlow,glintOn,glintSeam,glintFrom,glintTo,glintT;uniform vec3 goldTint;\n'+shader.fragmentShader.replace('#include <metalnessmap_fragment>',`
        #include <metalnessmap_fragment>
        diffuseColor.rgb=vec3(.038,.009,.004);
        roughnessFactor=.83;
        if(state>.5){
          float fill=smoothstep(0.,1.,level);
          vec3 lacquer=mix(vec3(.11,.004,.002),vec3(.30,.13,.058),fill);
          float caution=warn*smoothstep(.72,.98,fill);
          diffuseColor.rgb=mix(lacquer,vec3(.68,.018,.004),caution);
          roughnessFactor=.22+.14*fill-.08*caution;
        }
        if(state>1.5){
          float shine=lustre*smoothstep(2.,3.,state)*smoothstep(.2,.95,level);
          vec3 goldBase=mix(vec3(.29,.12,.034),goldTint,shine);
          // The red lacquer under the gold shows as a hairline along the edge, never on a line of a few pixels.
          float pixels=2./max(fwidth(edge),.0001);
          float worn=grain(vGrain*GRAINS*.12);
          float border=smoothstep(.93-.10*worn,1.,abs(edge))*smoothstep(6.,16.,pixels);
          diffuseColor.rgb=mix(goldBase*mix(1.,.86+.22*worn,.8),vec3(.10,.016,.007),border*.85);
          totalEmissiveRadiance+=goldTint*goldGlow*shine*(1.-border);
          metalnessFactor=mix(metalLo,metalHi,shine);
          metalnessFactor*=1.-border*.8;
          float polish=grain(vGrain*GRAINS*.045+7.);
          roughnessFactor=mix(roughLo,clamp(roughHi+roughVary*(polish-.5),.08,.8),shine);
        }
      `).replace('#include <normal_fragment_maps>',`#include <normal_fragment_maps>
        if(state>1.5){
          float gold=lustre*smoothstep(2.,3.,state);
          // Two sizes of relief: slow hand strokes, and powder grains that fade out before they are smaller than a pixel.
          vec3 slow=vGrain*GRAINS*.07,fine=vGrain*GRAINS*powderSize;
          float seen=1.-smoothstep(.35,1.1,length(fwidth(fine)));
          normal=normalize(normal
            +gold*strokes*(vec3(grain(slow),grain(slow+19.),grain(slow+37.))-.5)
            +gold*powder*seen*(vec3(grain(fine),grain(fine+19.),grain(fine+37.))-.5));
        }
      `).replace('#include <emissivemap_fragment>',`#include <emissivemap_fragment>
        if(glintOn>.5&&state>1.5&&(glintSeam<-.5||abs(vSeam-glintSeam)<.5)){
          float head=mix(glintFrom,glintTo,glintT);
          float d=(vAlong-head)/.0042;
          float band=exp(-d*d);
          totalEmissiveRadiance+=vec3(1.,.84,.46)*band*(1.-edge*edge)*1.7;
        }
      `)
    }
    const mesh=new T.Mesh(g,material)
    mesh.userData.ribbons=ribbons
    pivot.add(mesh)
    const cells=routes.flatMap(r=>r.route)
    function fit(fits){
      for(const {pair,route} of routes){
        const error=(fits[Math.floor(pair/10)-1]+fits[pair%10-1])/2
        for(const cell of route)cell.error=error
      }
      const pos=g.attributes.position
      for(const {sample,base} of sections){
        const centre=new V().fromBufferAttribute(pos,base+3)
        for(let j=base;j<base+7;j++){
          const p=new V().fromBufferAttribute(pos,j).lerp(centre,-.7*sample.error)
          pos.setXYZ(j,p.x,p.y,p.z)
        }
      }
      pos.needsUpdate=true
      const error=cells.reduce((sum,c)=>sum+c.error,0)/cells.length
      return .38+.115*(cells.length/65)+.34*error
    }
    function paint(){
      for(const {sample,base} of sections){
        // Fresh lacquer flows in, see flow. Everything else shows at once.
        const state=sample.gold??(sample.wet!=null?Math.max(.01,Math.min(1,coat.array[base])):0)
        coat.array.fill(state,base,base+7)
      }
      coat.needsUpdate=true
    }
    function flow(dt){
      let moved=false
      for(const {sample,base} of sections){
        const state=coat.array[base]
        if(sample.wet==null||sample.gold||state>=1)continue
        coat.array.fill(Math.min(1,state+dt/.11),base,base+7)
        moved=true
      }
      if(moved)coat.needsUpdate=true
    }
    return {mesh,routes,cells,paintLines:logical,level,lustre,warn,glint,fit,paint,flow,yaw,inside}
  })
}
