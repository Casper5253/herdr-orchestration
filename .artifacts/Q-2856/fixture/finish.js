import {meter,pulse,ring,percent,tip,bloom,grade,clearMoment,timing,clearTiming,showVerb,hideVerb,showScores,hideScores} from './meter.js'
import {clearOfFinger} from './touch-twist.js'
import * as T from 'three'
import {metal} from './metal.js'
import {sound,chime} from './finish-audio.js'
import {tool} from './tools.js'
import {paintLines,flowLineBranches,flowLineBranchGold} from './paint-lines.js'
const V=T.Vector3, Q=T.Quaternion
// Reuse identical FBX corners while preserving split normals and painted UVs.
export function shareCorners(g){
  const {position:p,normal:n,uv}=g.attributes
  const seen=new Map()
  const index=g.index.array
  for(let k=0;k<index.length;k++){
    const i=index[k]
    const hash=(Math.round(p.getX(i)*1e6)*73856093)^(Math.round(p.getY(i)*1e6)*19349663)^(Math.round(p.getZ(i)*1e6)*83492791)
    const j=seen.get(hash)
    if(j!==undefined&&p.getX(i)===p.getX(j)&&p.getY(i)===p.getY(j)&&p.getZ(i)===p.getZ(j)
      &&n.getX(i)===n.getX(j)&&n.getY(i)===n.getY(j)&&n.getZ(i)===n.getZ(j)
      &&uv.getX(i)===uv.getX(j)&&uv.getY(i)===uv.getY(j))index[k]=j
    else seen.set(hash,i)
  }
  g.index.needsUpdate=true
}
// Warm the actual framebuffer programs behind the arrival image.
export async function prepare({pivot,camera,scene,renderer,seams,glaze}){
  const zones=await metal(pivot,seams,glaze)
  const tools=tool(scene,camera)
  camera.updateMatrixWorld()
  renderer.setScissor(0,0,1,1)
  renderer.setScissorTest(true)
  if(renderer.compileAsync)await renderer.compileAsync(scene,camera)
  else for(let i=0;i<3;i++){
    tools.show(i,{x:innerWidth/2,y:innerHeight/2},true)
    renderer.render(scene,camera)
  }
  renderer.setScissorTest(false)
  tools.hide()
  for(const {mesh} of zones)mesh.visible=false
  return {zones,tools,reveal:seams?.reveal}
}
const dryMs=60000
const corridor=8
const fillTargetRadius=13, fillStartRadius=78
const mean=values=>values.reduce((n,v)=>n+v,0)/values.length
const score=(good,bad)=>good/(good+bad||1)
const xy=e=>new T.Vector2(e.clientX,e.clientY)
// On touch the brush tip sits this far above the finger, so the finger never hides the crack.
const TIP_LIFT=96
// The brush takes hold of a line this close to its tip, and keeps hold until the finger is this far off.
const CATCH=24, HOLD=44, LACQUER_FLOW_MS=110

export function outlineData(pivot){
  const shards=pivot.children.filter(c=>c.isMesh&&c.name.startsWith('Shard'))
  const outlineSamples=[],localBox={minX:Infinity,minY:Infinity,minZ:Infinity,maxX:-Infinity,maxY:-Infinity,maxZ:-Infinity}
  for(const mesh of shards){
    const pos=mesh.geometry.attributes.position
    const add=p=>{
      const q=p.clone().applyQuaternion(mesh.quaternion).add(mesh.position)
      outlineSamples.push({local:q})
      localBox.minX=Math.min(localBox.minX,q.x);localBox.maxX=Math.max(localBox.maxX,q.x)
      localBox.minY=Math.min(localBox.minY,q.y);localBox.maxY=Math.max(localBox.maxY,q.y)
      localBox.minZ=Math.min(localBox.minZ,q.z);localBox.maxZ=Math.max(localBox.maxZ,q.z)
    }
    const strided=Math.max(1,Math.floor(pos.count/512))
    for(let i=0;i<pos.count;i+=strided)add(new V().fromBufferAttribute(pos,i))
  }
  const horizontalExtent=Math.max(localBox.maxX-localBox.minX,localBox.maxZ-localBox.minZ)
  return {outlineSamples,tallPiece:localBox.maxY-localBox.minY>horizontalExtent*.85}
}

export function createFraming({pivot,camera,zones,reveal,outlineSamples,tallPiece,setLook,setZoom,getStage,resizeTarget=globalThis.window}){
  const yaw=zones[0]?.yaw??0
  const inside=!!zones[0]?.inside
  const brushPitches=[...new Set((zones.length?zones:[{inside}]).map(z=>z.inside?.65:-1.21))]
  const referencePose=stage=>new Q().setFromEuler(new T.Euler(stage===3?(reveal?.pitch??-.48):inside?.65:-1.21,-T.MathUtils.degToRad(yaw),0))
  function cameraFor(w,h,zoom){
    const aspect=w/h,cam=camera.clone()
    cam.aspect=aspect
    cam.fov=2*Math.atan(.337/Math.min(1,aspect/1.52))*180/Math.PI
    cam.zoom=zoom
    cam.position.set(camera.position.x-pivot.position.x,camera.position.y-pivot.position.y,camera.position.z-pivot.position.z)
    cam.quaternion.copy(camera.quaternion)
    cam.updateProjectionMatrix()
    cam.updateMatrixWorld(true)
    return cam
  }
  function boxAt(q,cam,w,h){
    const v=new V(),box={minX:Infinity,minY:Infinity,maxX:-Infinity,maxY:-Infinity}
    for(const sample of outlineSamples){
      v.copy(sample.local).applyQuaternion(q).project(cam)
      const x=(v.x+1)*w/2,y=(1-v.y)*h/2
      box.minX=Math.min(box.minX,x);box.maxX=Math.max(box.maxX,x)
      box.minY=Math.min(box.minY,y);box.maxY=Math.max(box.maxY,y)
    }
    box.width=box.maxX-box.minX
    box.height=box.maxY-box.minY
    return box
  }
  function referenceBox(stage,w,h,zoom){
    return boxAt(referencePose(stage),cameraFor(w,h,zoom),w,h)
  }
  function brushMaxWidth(w,h){
    const cam=cameraFor(w,h,1)
    let max=0
    for(const pitch of brushPitches)for(let i=0;i<24;i++){
      const q=new Q().setFromEuler(new T.Euler(pitch,-T.MathUtils.degToRad(yaw)+i*Math.PI/12,0))
      max=Math.max(max,boxAt(q,cam,w,h).width)
    }
    return max
  }
  const zoomCache=new Map()
  function targetZoom(w,h,stage){
    const key=w+'x'+h+':'+stage
    if(zoomCache.has(key))return zoomCache.get(key)
    const base=stage===3?1.81:1.74
    let span,target
    if(tallPiece){
      span=referenceBox(stage,w,h,1).height
      target=(stage===3?.45:.42)*h
    }else if(stage===3){
      span=referenceBox(stage,w,h,1).width
      target=Math.min(.70*w,.55*h)
    }else{
      span=brushMaxWidth(w,h)
      target=Math.min(.83*w,.55*h)
    }
    const zoom=span>0?Math.min(5,Math.max(base,target/span)):base
    zoomCache.set(key,zoom)
    return zoom
  }
  function enterStage(stage,pose){
    const zoom=targetZoom(innerWidth,innerHeight,stage)
    if(pose&&setLook)setLook(pose,zoom)
    else setZoom?.(zoom)
    return zoom
  }
  function resize(){
    const zoom=targetZoom(innerWidth,innerHeight,getStage())
    setZoom?.(zoom)
    return zoom
  }
  resizeTarget?.addEventListener?.('resize',resize)
  // Everything the finished piece covers in one full turn, so the score can stand still beside it.
  // In a turn each height only needs its widest point.
  let turnKey='',turnBox=null,rims=null
  function widest(){
    const low=Math.min(...outlineSamples.map(s=>s.local.y)),high=Math.max(...outlineSamples.map(s=>s.local.y))
    const bands=[]
    for(const {local} of outlineSamples){
      const n=Math.round((local.y-low)/(high-low||1)*63),r=Math.hypot(local.x,local.z)
      if(!bands[n]||r>bands[n].r)bands[n]={r,y:local.y}
    }
    return bands.filter(Boolean)
  }
  function sweep(w,h){
    if(turnKey===w+'x'+h)return turnBox
    const cam=cameraFor(w,h,targetZoom(w,h,3)),q=referencePose(3),v=new V()
    const all={minX:Infinity,minY:Infinity,maxX:-Infinity,maxY:-Infinity}
    for(const {r,y} of rims??=widest())for(let i=0;i<48;i++){
      v.set(r*Math.cos(i*Math.PI/24),y,r*Math.sin(i*Math.PI/24)).applyQuaternion(q).project(cam)
      const px=(v.x+1)*w/2,py=(1-v.y)*h/2
      all.minX=Math.min(all.minX,px);all.maxX=Math.max(all.maxX,px)
      all.minY=Math.min(all.minY,py);all.maxY=Math.max(all.maxY,py)
    }
    turnKey=w+'x'+h
    return turnBox={minX:all.minX-1,minY:all.minY-1,maxX:all.maxX+1,maxY:all.maxY+1}
  }
  return {referencePose,targetZoom,enterStage,resize,sweep}
}

export async function finish({pivot,camera,canvas,inspect,zones,tools,fits,startAtGold=false,reveal,onLastGold=null}){
  const guide=document.querySelector('#guide')
  const nextCrack=document.querySelector('#next-crack')
  const ghostPath=document.querySelector('#ghost-path')
  const pulseEl=document.querySelector('#pulse-path')
  const line=document.querySelector('em')
  const nav=document.querySelector('#gaps')
  for(const z of zones){
    z.paintLines??=paintLines(z.routes)
    z.crackRoutes??=z.routes
    z.routes=z.paintLines.map(line=>({route:line.main,line,pair:line.routeIds[0],seam:line.seam}))
  }
  const cells=zones.flatMap(z=>z.cells)
  const shards=pivot.children.filter(c=>c.isMesh&&c.name.startsWith('Shard'))
  const {outlineSamples,tallPiece}=outlineData(pivot)
  const blots=[],spills=[]
  const spot=new T.SphereGeometry(1,14,8)
  const lacquer=new T.MeshStandardMaterial({color:0x9f1f12,roughness:.19,side:T.DoubleSide})
  // A glossy lacquer drop: soft teardrop edge, a warm sheen and a clear highlight,
  // sized to the brush. The same mesh turns gold on the pale-crack step.
  const blotGeometry=new T.PlaneGeometry(2,2)
  const blotMaterial=new T.ShaderMaterial({
    uniforms:{gold:{value:0}},transparent:true,depthWrite:false,side:T.DoubleSide,
    polygonOffset:true,polygonOffsetFactor:-1,polygonOffsetUnits:-1,
    vertexShader:`varying vec2 vUv;
      void main(){vUv=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}`,
    fragmentShader:`varying vec2 vUv;uniform float gold;
      void main(){
        vec2 p=vUv*2.-1.;
        float head=length(vec2(p.x*1.12,p.y-.16))/.78;
        float tail=length(vec2(p.x/.34,(p.y+.34)/.52));
        float d=min(head,tail);
        float edge=smoothstep(1.,.70,d);
        if(edge<.004)discard;
        vec3 n=normalize(vec3(p.x*.80,p.y*.80,sqrt(max(0.,1.-dot(p,p)))));
        vec3 L=normalize(vec3(-.42,.55,.72));
        float spec=pow(max(dot(n,L),0.),64.)*1.35;
        float rim=pow(1.-n.z,2.4)*.20;
        vec3 wet=mix(vec3(.10,.004,.002),vec3(.34,.055,.024),smoothstep(-1.,.5,p.y));
        vec3 gilt=mix(vec3(.26,.13,.02),vec3(.88,.60,.16),smoothstep(-1.,.8,p.y));
        vec3 base=mix(wet,gilt,gold);
        vec3 color=base*(.82+.18*n.z)+vec3(1.,.92,.74)*spec*(1.-.35*gold)+vec3(.88,.34,.12)*rim;
        gl_FragColor=vec4(color,edge);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`
  })
  const ray=new T.Raycaster()
  let stage=0,zone=0,age=0,closing=false,space=false,paused=false,hand=null,hover
  let traced=0,missed=0,wasted=0,ghost=null,ghostPlayed=false
  let touch=globalThis.matchMedia?.('(pointer:coarse)').matches??false
  let prompt=false,promptSeen=false,lastAction=performance.now()
  const glintDuration=460
  function maxAlong(z){let m=0;for(const {route} of z.routes)for(const c of route)m=Math.max(m,c.along??0);return m}
  function glint(z,seam,from,to){
    const g=z.glint
    if(!g)return
    g.on.value=1
    g.seam.value=seam
    g.from.value=from
    g.to.value=to
    g.t.value=0
    g.start=performance.now()
  }
  function glintTick(now){
    for(const z of zones){
      const g=z.glint
      if(!g||g.on.value<.5)continue
      const u=(now-g.start)/glintDuration
      if(u>=1){g.on.value=0;g.t.value=1;continue}
      g.t.value=u
    }
  }
  function stepVerb(){
    if(stage===0)return 'Trace'
    if(stage===1)return hand?'Release':touch?'Hold':'Pour'
    if(stage===2)return 'Tap'
    return ''
  }
  function promptPoint(){
    if(hover)return hover
    const z=active()
    if(stage===1)return z.mouth?.xy??{x:innerWidth/2,y:innerHeight/2}
    if(stage===2)return breathMark(z)
    return remaining(z)[0]?.xy??{x:innerWidth/2,y:innerHeight/2}
  }
  function settlePrompt(){
    if(!prompt)return
    prompt=false
    hideVerb()
  }
  function updatePrompt(){
    if(stage===3||closing||age<.85){settlePrompt();return}
    if(hand){settlePrompt();return}
    const now=performance.now()
    if(prompt){
      const text=stepVerb()
      if(text)showVerb(text,promptPoint())
      return
    }
    if((promptSeen||touch&&stage)&&now-lastAction<5000)return
    const text=stepVerb()
    if(!text)return
    prompt=true
    promptSeen=true
    showVerb(text,promptPoint())
  }
  const active=()=>zones[zone]
  const left=(z,now)=>Math.ceil(Math.min(...z.cells.filter(c=>c.wet!=null&&!c.gold).map(c=>c.wet+dryMs-now))/1000)
  const needed=c=>stage===0?c.wet==null:!c.gold
  const remaining=z=>z.cells.filter(needed)
  const finished=z=>stage===1?z.quality!=null:remaining(z).length===0
  const lacquerShown=z=>z.cells.every(c=>c.wet!=null&&performance.now()-c.wet>=LACQUER_FLOW_MS)
  const goldDone=z=>z.goldState?.runs.every(run=>run.every(c=>c.gold))&&z.cells.every(c=>c.gold)
  const project=p=>{
    const clip=p.clone().applyQuaternion(pivot.quaternion).add(pivot.position).project(camera)
    return new T.Vector2((clip.x+1)*innerWidth/2,(1-clip.y)*innerHeight/2)
  }
  const scratch=new V()
  function measureOutline(){
    const box={minX:Infinity,minY:Infinity,maxX:-Infinity,maxY:-Infinity}
    for(const sample of outlineSamples){
      scratch.copy(sample.local).applyQuaternion(pivot.quaternion).add(pivot.position).project(camera)
      const x=(scratch.x+1)*innerWidth/2,y=(1-scratch.y)*innerHeight/2
      box.minX=Math.min(box.minX,x);box.maxX=Math.max(box.maxX,x)
      box.minY=Math.min(box.minY,y);box.maxY=Math.max(box.maxY,y)
    }
    box.width=box.maxX-box.minX
    box.height=box.maxY-box.minY
    return box
  }
  const framing=createFraming({
    pivot,camera,zones,reveal,outlineSamples,tallPiece,
    setLook:(pose,zoom)=>inspect.look(pose,zoom),
    setZoom:zoom=>inspect.setZoom?.(zoom),
    getStage:()=>stage,
    resizeTarget:globalThis.window
  })
  function scores(){
    return [
      1-mean(fits),
      cells.filter(c=>c.wet!=null).length/cells.length*score(traced,missed),
      mean(zones.map(z=>z.quality??0)),
      cells.filter(c=>c.gold===3).length/(cells.length+4*wasted)
    ]
  }
  function cast(pos){
    ray.setFromCamera({x:pos.x*2/innerWidth-1,y:1-pos.y*2/innerHeight},camera)
    return ray.intersectObjects(shards,false)[0]
  }
  function mark(pos){
    if(blots.length>=60)return
    const hit=cast(pos)
    if(!hit)return
    const normal=hit.face.normal.clone().normalize()
    const up=new V(0,1,0)
    const upT=up.clone().addScaledVector(normal,-up.dot(normal))
    if(upT.lengthSq()<1e-8)upT.set(0,0,1)
    upT.normalize()
    const side=new V().crossVectors(upT,normal).normalize()
    const dot=new T.Mesh(blotGeometry,blotMaterial)
    dot.position.copy(pivot.worldToLocal(hit.point.clone()).addScaledVector(normal,.00015))
    dot.quaternion.setFromRotationMatrix(new T.Matrix4().makeBasis(side,upT,normal))
    const size=.00155+.00055*Math.abs(Math.sin(hit.point.x*137+hit.point.y*311+hit.point.z*719))
    dot.scale.setScalar(size)
    dot.renderOrder=1
    pivot.add(dot)
    blots.push(dot)
  }
  function spillAt(pos){
    if(spills.length>=60)return
    const step=Math.max(6,innerHeight/90)
    const hits=[]
    for(let k=0;k<10;k++){
      const hit=cast({x:pos.x+Math.sin(k*1.9)*step*.16,y:pos.y+k*step})
      if(hit)hits.push(hit)
    }
    if(!hits.length)return
    const eye=pivot.worldToLocal(camera.position.clone())
    const points=hits.map(hit=>{
      const p=pivot.worldToLocal(hit.point.clone())
      const n=hit.face.normal.clone().normalize()
      if(n.dot(eye.clone().sub(p))<0)n.negate()
      return {p:p.addScaledVector(n,.00052),n}
    })
    for(let i=0;i<points.length;i++){
      const before=points[Math.max(0,i-1)].p,after=points[Math.min(points.length-1,i+1)].p
      const fall=after.clone().sub(before)
      fall.addScaledVector(points[i].n,-fall.dot(points[i].n))
      if(fall.lengthSq()<1e-8){
        fall.set(0,-1,0).addScaledVector(points[i].n,points[i].n.y)
        if(fall.lengthSq()<1e-8)fall.set(1,0,0).addScaledVector(points[i].n,-points[i].n.x)
        if(fall.lengthSq()<1e-8)fall.set(0,0,1).addScaledVector(points[i].n,-points[i].n.z)
      }
      points[i].fall=fall.normalize()
      points[i].side=new V().crossVectors(points[i].fall,points[i].n).normalize()
    }
    const vertices=[],normals=[],indices=[]
    for(let i=0;i<points.length;i++){
      const {p,n,side}=points[i]
      const width=(i? .00155:.0027)*(1-i/(points.length*2.2))
      for(const sign of [-1,1]){
        vertices.push(...p.clone().addScaledVector(side,sign*width).toArray())
        normals.push(...n.toArray())
      }
      if(i){
        const a=i*2
        indices.push(a-2,a,a-1,a-1,a,a+1)
      }
    }
    const ribbonGeometry=new T.BufferGeometry()
    ribbonGeometry.setAttribute('position',new T.Float32BufferAttribute(vertices,3))
    ribbonGeometry.setAttribute('normal',new T.Float32BufferAttribute(normals,3))
    ribbonGeometry.setIndex(indices)
    const group=new T.Group()
    group.add(new T.Mesh(ribbonGeometry,lacquer))
    for(const [i,size,length] of [[0,.0032,.0025],[points.length-1,.0018,.0029]]){
      const {p,n,side,fall}=points[i]
      const drop=new T.Mesh(spot,lacquer)
      drop.position.copy(p)
      drop.quaternion.setFromRotationMatrix(new T.Matrix4().makeBasis(side,fall,n))
      drop.scale.set(size,length,.00068)
      group.add(drop)
    }
    pivot.add(group)
    spills.push(group)
  }
  function feedback(ok){
    pulse(ok)
    sound(ok?stage:0)
  }
  function clearGhost(){
    ghost=null
    ghostPath.setAttribute('d','')
    tools.hideGhost()
  }
  function beginGhost(z){
    const cell=remaining(z)[0]
    if(!cell?.xy)return false
    const to=cell.xy.clone()
    const from=to.clone().add(new T.Vector2(-42,13))
    ghost={time:0,from,to,duration:1.25}
    ghostPath.setAttribute('d','M'+from.x.toFixed(1)+' '+from.y.toFixed(1)+'L'+to.x.toFixed(1)+' '+to.y.toFixed(1))
    return true
  }
  function updateGhost(dt){
    if(stage!==2||ghostPlayed)return
    if(hand||closing){
      clearGhost()
      ghostPlayed=true
      return
    }
    if(!ghost&&(age<.85||!beginGhost(active())))return
    ghost.time+=dt
    const u=ghost.time/ghost.duration
    const travel=T.MathUtils.smoothstep(u,.18,.52)
    tools.ghost(ghost.from.clone().lerp(ghost.to,travel))
    if(u<.96)return
    clearGhost()
    ghostPlayed=true
  }
  function frame(){
    const z=active()
    const pose=new Q().setFromEuler(new T.Euler(stage===3?(reveal?.pitch??-.48):z.inside?.65:-1.21,-T.MathUtils.degToRad(z.yaw),0))
    framing.enterStage(stage,pose)
    age=0
    paused=false
  }
  function select(i){
    zone=i
    closing=false
    hand=null
    hover=null
    prompt=false
    promptSeen=false
    lastAction=performance.now()
    hideVerb()
    hideScores()
    guide.setAttribute('d','')
    nextCrack.setAttribute('d','')
    tools.hide()
    clearGhost()
    ring(null)
    clearTiming()
    pulseEl.setAttribute('d','')
    frame()
  }
  function complete(){
    closing=true
    age=0
    hand=null
    settlePrompt()
    nextCrack.setAttribute('d','')
    guide.setAttribute('d','')
    ring(null)
    clearTiming()
    pulseEl.setAttribute('d','')
    tools.hide()
    if(zones.every(finished))chime()
  }
  function advance(){
    const next=zones.findIndex(z=>!finished(z))
    if(next>=0)return select(next)
    stage++
    if(stage===2){
      for(const z of zones)z.warn.value=0
      resetGold()
      ghostPlayed=true
    }
    if(stage===3){
      const storyGoesOn=onLastGold?.(Object.freeze(scores()))
      hideVerb()
      nav.replaceChildren()
      const next=document.querySelector('#next-piece')
      if(next&&!storyGoesOn){
        if(reveal){
          next.href=reveal.href
          next.textContent=reveal.label
        }
        next.hidden=false
      }
    }
    select(0)
  }
  for(const [i,z] of zones.entries()){
    z.mesh.visible=true
    z.target=z.fit(fits)
    const longest=z.routes.reduce((a,b)=>a.route.length>b.route.length?a:b).route
    z.mouth=longest[Math.floor(longest.length/2)]
    z.button=document.createElement('button')
    z.button.onclick=()=>{if(!closing&&!hand&&i!==zone)select(i)}
    nav.append(z.button)
  }

  function distanceToSegment(p,a,b){
    const dx=b.x-a.x,dy=b.y-a.y
    const u=T.MathUtils.clamp(((p.x-a.x)*dx+(p.y-a.y)*dy)/(dx*dx+dy*dy||1),0,1)
    return Math.hypot(p.x-a.x-u*dx,p.y-a.y-u*dy)
  }
  function strokeRoute(z,pos){
    let best,nearest=corridor
    for(const {route} of z.routes){
      for(let i=0;i<route.length;i++){
        const a=route[i],b=route[i+1]
        const d=b?distanceToSegment(pos,a.xy,b.xy):pos.distanceTo(a.xy)
        if(d<nearest){nearest=d;best=route}
      }
    }
    return best
  }
  function routeFor(z,from,to){
    const delta=to.clone().sub(from),length=delta.length()
    if(!length)return
    const unit=delta.divideScalar(length)
    let best,score=Infinity
    for(const {route} of z.routes){
      let fromD=Infinity,toD=Infinity,align=-1
      for(let j=0;j<route.length;j++){
        const p=route[j].xy
        fromD=Math.min(fromD,p.distanceTo(from))
        toD=Math.min(toD,p.distanceTo(to))
        if(j){
          const seg=route[j].xy.clone().sub(route[j-1].xy),len=seg.length()
          if(len>0)align=Math.max(align,Math.abs(unit.dot(seg.divideScalar(len))))
        }
      }
      if(fromD>corridor||toD>corridor||align<.72)continue
      const s=fromD+toD+(1-align)*4
      if(s<score){score=s;best=route}
    }
    return best
  }
  // Interpolate short substeps so event frequency cannot turn a crossing into a trace.
  function trace(to,now){
    const z=active()
    const delta=to.clone().sub(hand.pos)
    const dist=delta.length()
    if(dist<.01)return
    const steps=Math.ceil(dist/3)
    const stride=dist/steps
    const unit=delta.normalize()
    if(!hand.route){
      hand.route=routeFor(z,hand.pos,to)??strokeRoute(z,hand.pos)
      if(!hand.route){
        mark(to)
        tip('miss','Lift and restart on the line',to)
        hand=null
        return feedback(false)
      }
    }
    let changed=false,miss=false,lastPos=hand.pos
    for(let i=1;i<=steps;i++){
      const pos=hand.pos.clone().addScaledVector(unit,stride*i)
      lastPos=pos
      let inside=false,along=false
      const route=hand.route
      for(let j=1;j<route.length;j++){
        const a=route[j-1],b=route[j]
        if(distanceToSegment(pos,a.xy,b.xy)>corridor)continue
        inside=true
        if(Math.abs(unit.dot(b.xy.clone().sub(a.xy).normalize()))<.72)continue
        along=true
        for(const c of [a,b]){
          if(c.wet!=null||c.xy.distanceTo(pos)>corridor||Math.abs(unit.dot(c.xy.clone().sub(pos)))>4)continue
          c.wet=now
          changed=true
        }
      }
      if(along)traced+=stride
      else{missed+=stride;miss=true}
      if(!inside){
        mark(pos)
        tip('miss','Lift and restart on the line',pos)
        hand=null
        break
      }
    }
    if(changed)z.paint()
    if(miss||changed){feedback(!miss);lastAction=performance.now()}
    if(finished(z)&&lacquerShown(z)){clearMoment(lastPos);complete()}
  }
  // Where on a line a point falls: the place counted in cells, the spot itself and how far off it is.
  function nearest(route,p,from=0,to=route.length-1){
    let best=null
    for(let i=Math.max(1,Math.floor(from)+1);i<=Math.min(route.length-1,Math.ceil(to));i++){
      const a=route[i-1].xy,b=route[i].xy,dx=b.x-a.x,dy=b.y-a.y
      const u=T.MathUtils.clamp(((p.x-a.x)*dx+(p.y-a.y)*dy)/(dx*dx+dy*dy||1),0,1)
      const q=new T.Vector2(a.x+u*dx,a.y+u*dy),d=q.distanceTo(p)
      if(!best||d<best.d)best={route,s:i-1+u,q,d}
    }
    return best
  }
  const endNear=(route,q)=>route[0].xy.distanceTo(q)<route.at(-1).xy.distanceTo(q)?0:route.length-1
  // With a finger the brush holds the line, runs along it and takes the corners by itself.
  function glide(to,now){
    const z=active(),dist=to.distanceTo(hand.pos),steps=Math.ceil(dist/3)
    if(!steps)return
    const stride=dist/steps,fade=Math.exp(-stride/14)
    let changed=false
    const wet=(route,a,b)=>{
      for(let i=Math.round(Math.min(a,b));i<=Math.round(Math.max(a,b));i++)if(route[i].wet==null){route[i].wet=now;changed=true}
      const rest=route.filter(c=>c.wet==null)
      if(rest.length&&rest.length<=2&&rest.length<route.length/3){for(const c of rest)c.wet=now;changed=true}
    }
    for(let i=1;i<=steps;i++){
      const pos=hand.pos.clone().lerp(to,i/steps),on=hand.on
      let best=null,cost=Infinity
      for(const {route} of z.routes){
        const same=on?.route===route,pinned=same&&on.painting
        const reach=Math.max(6,Math.min(12,Math.floor(route.length/2)-1))
        const n=pinned?nearest(route,pos,on.s-reach,on.s+reach):nearest(route,pos)
        if(!n||n.d>(on?HOLD:CATCH)||on&&!same&&n.q.distanceTo(on.q)>HOLD)continue
        const c=n.d-(pinned?7:0)+(route.every(c=>c.wet!=null)?4:0)
        if(c<cost){cost=c;best=n}
      }
      hand.goal=(best?.q??pos).clone()
      if(!best){hand.on=null;continue}
      if(!on){hand.on={...best,from:best.s,total:0,run:0,way:0,painting:false};continue}
      if(best.route===on.route){
        if(!on.painting&&Math.abs(best.s-on.s)>6){
          Object.assign(on,best,{from:best.s,total:0,run:0,way:0,painting:false})
          continue
        }
        const run=best.q.distanceTo(on.q)
        on.total+=run
        on.run=on.run*fade+run
        on.way=on.way*fade+stride
        // Coming in from the side stays dry. Only running along the line paints.
        if(on.painting)wet(best.route,on.s,best.s)
        else if(best.d>=14){on.from=best.s;on.total=0}
        else if(on.total>9&&on.run>.75*on.way){
          on.painting=true
          let from=on.from
          if(best.s>=on.from&&on.from<=6)from=0
          if(best.s<on.from&&best.route.length-1-on.from<=6)from=best.route.length-1
          wet(best.route,from,best.s)
        }
      }else{
        if(on.painting){
          const last=endNear(on.route,best.q),first=endNear(best.route,on.q)
          if(on.route[last].xy.distanceTo(on.q)<HOLD)wet(on.route,on.s,last)
          if(best.route[first].xy.distanceTo(on.q)<HOLD)wet(best.route,first,best.s)
        }
        on.from=best.s;on.total=on.run=on.way=0
      }
      if(on.painting){if(best.d<=CATCH)traced+=stride;else missed+=stride/2}
      Object.assign(on,best)
    }
    if(changed){z.paint();feedback(true);lastAction=now}
    if(finished(z)&&lacquerShown(z)){clearMoment(hand.goal);complete()}
  }
  function pour(now){
    const z=active()
    z.amount=Math.min(1,(now-hand.start)/2450)
    z.level.value=z.amount/z.target
    z.warn.value=z.amount>z.target?1:0
  }
  const fillRadius=z=>Math.max(5,fillStartRadius-(fillStartRadius-fillTargetRadius)*(z.amount/z.target||0))
  function releasePour(now){
    pour(now)
    const z=active()
    const error=z.amount-z.target
    const perfect=Math.abs(error)<=.035
    const spilled=error>=.09
    if(Math.abs(error)>.075){
      if(spilled)spillAt(z.mouth.xy.clone().add(new T.Vector2(10,0)))
      tip('miss',error<0?'Too little. Pour again':'Too much. Pour again',z.mouth.xy)
      cancel()
      feedback(false)
      return
    }
    z.quality=perfect?1:1-Math.abs(error)*3.2
    z.warn.value=error>.02?1:0
    z.fillGrade=perfect?'Perfect':'Close'
    feedback(perfect)
    lastAction=performance.now()
    grade(z.fillGrade,perfect?'perfect':'close',z.mouth.xy)
    if(perfect)glint(z,-1,0,maxAlong(z))
    complete()
  }
  function resetGold(){
    for(const z of zones){
      const st={grade:null,gradeUntil:0,run:0,phase:0}
      st.runs=z.routes.flatMap(({route,line},seam)=>{
        const chunks=[],count=Math.max(1,Math.round(route.length/7))
        for(let i=0;i<count;i++){
          const chunk=route.slice(Math.round(i*route.length/count),Math.round((i+1)*route.length/count))
          // Lines end where they meet, so the spot sits towards the free end.
          chunk.spot=chunk[Math.floor(chunk.length*.3)]
          chunk.seam=line?.seam??seam
          chunk.from=chunk[0]?.along??0
          chunk.to=chunk.at(-1)?.along??chunk.from
          chunks.push(chunk)
        }
        return chunks
      })
      // Every next spot lies as far as it can from the last one, so the eye travels over the piece.
      for(let i=1;i<st.runs.length;i++){
        const last=st.runs[i-1].spot.p
        let far=i
        for(let j=i+1;j<st.runs.length;j++)if(st.runs[j].spot.p.distanceTo(last)>st.runs[far].spot.p.distanceTo(last))far=j
        st.runs.splice(i,0,st.runs.splice(far,1)[0])
      }
      z.goldState=st
      for(const c of z.cells)c.wet=performance.now()
    }
    blotMaterial.uniforms.gold.value=1
  }
  function breathRun(z){
    const st=z.goldState
    if(!st||!st.runs.length)return null
    return st.runs[st.run%st.runs.length]
  }
  function breathMark(z){
    return breathRun(z)?.spot.xy??hover??new T.Vector2(innerWidth/2,innerHeight/2)
  }
  const breathRadius=st=>Math.max(6,fillStartRadius-(fillStartRadius-fillTargetRadius)*Math.min(1,st.phase/.9))
  function nextRun(z,mark){
    const st=z.goldState
    st.run=(st.run+1)%st.runs.length
    st.phase=0
    if(goldDone(z)){
      if(mark)clearMoment(mark)
      complete()
    }
  }
  function breathTap(now){
    const z=active()
    const st=z.goldState
    if(!st)return
    const error=Math.abs(hand.radius-fillTargetRadius)
    const tapped=now-hand.start<=320 && !hand.strayed && hand.run===st.run && st.phase>=hand.phase
    const perfect=error<=4.5
    const close=error<=13
    if(tapped&&close){
      const run=breathRun(z)
      const at=breathMark(z)
      for(const c of run??[]){
        if(!c.gold)c.gold=perfect?3:2
      }
      z.paint()
      bloom(at)
      feedback(perfect)
      lastAction=performance.now()
      if(perfect&&run)glint(z,run.seam??-1,run.from??0,run.to??0)
      nextRun(z,at)
      st.grade=perfect?'Perfect':'Close'
      st.gradeUntil=performance.now()+600
      grade(st.grade,perfect?'perfect':'close',at,closing?null:breathMark(z))
    }else{
      wasted++
      st.grade='Missed'
      tip('miss',tapped?'Off the breath':touch?'A short tap is enough':'Tap briefly inside the circle',breathMark(z))
      feedback(false)
    }
  }
  function breathTick(z,dt){
    const st=z.goldState
    if(!st)return
    st.phase=Math.min(1.2,st.phase+dt/1.55)
    if(st.phase>=1.2){
      wasted++
      st.grade='Missed'
      tip('miss','Off the breath',breathMark(z))
      feedback(false)
      if(hand)hand.strayed=true
      st.phase=0
      return
    }
    const run=breathRun(z)
    if(run){
      let pd=''
      for(const c of run){
        if(c.gold||!c.xy)continue
        pd+=(pd?'L':'M')+c.xy.x.toFixed(1)+' '+c.xy.y.toFixed(1)
      }
      pulseEl.setAttribute('d',pd)
      pulseEl.style.opacity=(.35+.55*Math.min(1,st.phase)).toFixed(2)
      pulseEl.style.strokeDashoffset=(-st.phase*32).toFixed(1)
    }
  }
  // Pouring and gold need only the timing, so on touch any place on the screen will do.
  function point(e){
    const pos=xy(e)
    if(touch&&stage===0)pos.add(clearOfFinger(TIP_LIFT))
    return pos
  }
  function press(e){
    if(hand){e.stopImmediatePropagation();return}
    touch=e.pointerType==='touch'
    if(stage===3||space||e.button!==0){paused=true;return}
    e.stopImmediatePropagation()
    if(age<.85||closing||!e.isPrimary)return
    lastAction=performance.now()
    settlePrompt()
    if(stage===2&&ghost){
      clearGhost()
      ghostPlayed=true
    }
    const pos=point(e)
    hover=touch&&stage?null:pos
    const z=active()
    const input={id:e.pointerId,pos,start:performance.now(),clientX:e.clientX,clientY:e.clientY}
    if(stage===0){
      if(!touch&&!strokeRoute(z,pos)){
        missed+=corridor
        mark(pos)
        tip('miss','Start on the pale line',pos)
        return feedback(false)
      }
      input.route=null
      if(touch){input.goal=pos.clone();input.shown=hover=pos.clone()}
    }else{
      const target=stage===1?z.mouth.xy:breathMark(z)
      if(!touch&&pos.distanceTo(target)>fillTargetRadius+3){
        tip('miss','Aim inside the circle',target)
        return feedback(false)
      }
      if(stage===2){
        const st=z.goldState
        Object.assign(input,{radius:breathRadius(st),run:st.run,phase:st.phase})
      }else feedback(true)
    }
    canvas.setPointerCapture(e.pointerId)
    hand=input
  }
  function move(e){
    if(hand?e.pointerId!==hand.id:e.pointerType==='touch')return
    hover=point(e)
    if(!hand||e.pointerId!==hand.id)return
    e.stopImmediatePropagation()
    hand.clientX=e.clientX
    hand.clientY=e.clientY
    if(touch&&stage){hover=null;return}
    if(stage===0&&touch){
      const pos=hover
      glide(pos,performance.now())
      hover=hand?.shown??null
      hand?.pos.copy(pos)
      return
    }
    if(stage===0)trace(hover,performance.now())
    if(stage===1 && hover.distanceTo(active().mouth.xy)>fillTargetRadius+6){
      cancel()
      tip('miss','Keep the spout in the circle',active().mouth.xy)
      feedback(false)
    }
    if(stage===2 && hover.distanceTo(breathMark(active()))>fillTargetRadius+3)hand.strayed=true
    if(hand)hand.pos.copy(hover)
  }
  function cancel(){
    if(hand&&stage===1){
      active().amount=0
      active().level.value=0
      active().warn.value=0
    }
    hand=null
  }
  function release(e){
    if(paused&&stage<3&&!space&&!resumeOnFocus)frame()
    if(hand?.id!==e.pointerId)return
    if(e.type!=='pointerup')return cancel()
    if(e.clientX!==hand.clientX||e.clientY!==hand.clientY)move(e)
    if(!hand)return
    const now=performance.now()
    if(stage===1)releasePour(now)
    if(stage===2)breathTap(now)
    hand=null
    lastAction=performance.now()
  }
  canvas.addEventListener('pointerdown',press,true)
  canvas.addEventListener('pointermove',move,true)
  canvas.addEventListener('pointerleave',()=>hover=null)
  for(const event of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(event,release,true)
  let resumeOnFocus=false,recoveredSpace=false
  window.addEventListener('blur',()=>{
    if(space&&paused)resumeOnFocus=true
    space=false;cancel();hover=null
  })
  window.addEventListener('focus',()=>{
    if(resumeOnFocus&&paused&&stage<3&&!closing){
      frame()
      // The old physical Space release may still arrive after recovery.
      recoveredSpace=true
    }
    resumeOnFocus=false
  })
  window.addEventListener('keydown',e=>{
    if(e.code!=='Space'||(e.repeat&&(resumeOnFocus||recoveredSpace)))return
    resumeOnFocus=false
    recoveredSpace=false
    space=true
    cancel()
  })
  window.addEventListener('keyup',e=>{
    if(e.code!=='Space')return
    space=false
    if(!recoveredSpace&&stage<3)frame()
  })
  function draw(){
    const z=active()
    const dangling=remaining(z)
    let nextD=''
    if(stage===1){
      const over=z.amount>z.target+.02
      timing(z.mouth.xy,fillTargetRadius,hand?fillRadius(z):null,over?'over':'')
      guide.setAttribute('d','')
    }else if(stage===2){
      const st=z.goldState
      const radius=st?breathRadius(st):null
      const error=radius==null?99:Math.abs(radius-fillTargetRadius)
      timing(breathMark(z),fillTargetRadius,radius,error<=4.5?'hit':error<=13?'':'')
      guide.setAttribute('d','')
    }else{
      clearTiming()
      let d=''
      for(const {route} of z.routes){
        let start=true
        for(const c of route){
          if(!needed(c)){start=true;continue}
          const {x,y}=c.xy
          d+=(start?'M':'L')+x.toFixed(1)+' '+y.toFixed(1)+(start?'l.1 0':'')
          start=false
        }
      }
      guide.setAttribute('d',d)
      guide.style.strokeWidth=stage===0?'5':'7'
      guide.style.opacity=stage===0?'.72':'.46'
      const near=hover&&strokeRoute(z,hover)
      ring(hover,near,corridor)
    }
    nextCrack.setAttribute('d',nextD)
    const target=stage===1?z.mouth.xy:hover??dangling[0]?.xy
    if(target){
      if(ghost)tools.hide()
      else tools.show(stage,target,!!hand)
    }
  }
  function display(now,outlineBox=null){
    const z=active()
    line.hidden=true
    const gap='   '+(zone+1)+' / '+zones.length
    if(stage===0){
      const coverage=1-remaining(z).length/z.cells.length
      meter('Lacquer'+gap,coverage,'Trace one pale crack per stroke',
        'Accuracy '+percent(score(traced,missed))+'   /   '+blots.length+' blots')
    }else if(stage===1){
      const result=z.fillGrade??(z.amount>z.target+.09?'Spilled':z.amount<z.target-.09?'Sunken':'Close')
      meter('Fill'+gap,z.amount??0,closing?result:(hand?'Release when the rings meet':(touch?'Hold anywhere. Release when the rings meet.':'Hold at the circle. Release when the rings meet.')),
        'Target '+percent(z.target)+'   /   '+ (z.inside?'Base':'Wall'))
    }else if(stage===2){
      const coverage=1-remaining(z).length/z.cells.length
      const st=z.goldState
      // A pause or a closing gap stops the breath clock, but the meter still draws.
      if(st.grade!=='Missed'&&now>=st.gradeUntil)st.grade=null
      meter('Gold'+gap,coverage,touch?'Tap anywhere as the rings meet':'Tap the centre as the rings meet','Breath '+(st?.grade??'wait')+'   /   Shine '+percent(scores()[3]))
    }else{
      const grades=scores(),total=mean(grades)
      const grade=total>=.85?'Masterwork':total>=.65?'Fine repair':'Weathered gold'
      meter(grade,total,'Fit '+percent(grades[0])+'   /   Lacquer '+percent(grades[1]),
        'Fill '+percent(grades[2])+'   /   Gold '+percent(grades[3])+'\n'+blots.length+' gold flecks   /   '+spills.length+' spills',true)
      const bestIndex=grades.indexOf(Math.max(...grades))
      const best=[
        'Best: your steadiest fit.',
        'Best: your cleanest brushwork.',
        'Best: your evenest pour.',
        'Best: your brightest gold.'
      ][bestIndex]
      const box=outlineBox??measureOutline()
      showScores({box,sweep:framing.sweep(innerWidth,innerHeight)},{grade,values:{fit:grades[0],lacquer:grades[1],fill:grades[2],gold:grades[3]},best})
      return
    }
    hideScores()
    for(const [i,item] of zones.entries()){
      const done=finished(item)
      item.button.disabled=done
      item.button.setAttribute('aria-current',String(i===zone))
      const label=done?'✓':String(i+1)
      if(item.button.textContent!==label)item.button.textContent=label
    }
  }
  if(startAtGold){
    const now=performance.now()
    for(const z of zones){
      for(const c of z.cells){c.wet=now;c.gold=undefined}
      z.amount=z.target
      z.level.value=1
      z.quality=1
      z.fillGrade='Perfect'
      z.warn.value=0
      z.paint()
    }
    traced=1
    missed=0
    stage=2
    resetGold()
    ghostPlayed=true
  }
  select(0)
  if(import.meta.env?.DEV)window.craft=()=>{
    const z=active(),st=z.goldState
    const run=st?breathRun(z):null
    const mark=breathMark(z)
    return {
      stage,zone,age,closing,scores:scores(),grade:mean(scores()),blots:blots.length,spills:spills.length,wasted,
      ghost:ghost&&{time:ghost.time,from:ghost.from.toArray(),to:ghost.to.toArray()},
      tips:[...document.querySelectorAll('.tip')].map(node=>({kind:node.dataset.kind,text:node.textContent})),
      bloom:!!document.querySelector('.bloom'),
      fill:{target:z.target,amount:z.amount,grade:z.fillGrade??null,radius:fillRadius(z),targetRadius:fillTargetRadius},
      gaps:zones.map(item=>({target:item.target,amount:item.amount,quality:item.quality,grade:item.fillGrade??null,left:left(item,performance.now())})),
      lustre:active().lustre.value,
      mouth:active().mouth.xy?.toArray(),
      breath:st?{phase:st.phase,radius:breathRadius(st),targetRadius:fillTargetRadius,perfect:Math.abs(breathRadius(st)-fillTargetRadius)<=4.5,close:Math.abs(breathRadius(st)-fillTargetRadius)<=13,grade:st.grade??null,mark:mark.toArray(),run:run?run.map(c=>({xy:c.xy?.toArray(),gold:c.gold})):[]}:null,
      goldCells:z.cells.filter(c=>c.gold===3).length,
      routes:active().routes.map(({route})=>route.map(c=>({xy:c.xy?.toArray(),wet:c.wet,gold:c.gold})))
    }
  }
  const step=dt=>{
    age+=dt
    const now=performance.now()
    glintTick(now)
    if(stage===3){
      if(!paused&&!space)inspect.spin(dt*.22*T.MathUtils.smoothstep(age,0,2))
      updatePrompt()
      const box=measureOutline()
      display(now,box)
      return
    }
    for(const c of active().cells)c.xy=project(c.p)
    if(hand&&stage===1)pour(now)
    if(hand?.shown)hand.shown.lerp(hand.goal,1-Math.exp(-dt*32))
    active().flow?.(dt)
    const flowZ=active()
    if(flowLineBranches(flowZ.paintLines,now)||flowLineBranchGold(flowZ.paintLines,now))flowZ.paint()
    if(stage===0&&!closing&&finished(flowZ)&&lacquerShown(flowZ))complete()
    if(stage===2&&!closing&&goldDone(flowZ))complete()
    updatePrompt()
    display(now)
    if(closing){
      if(age>.75)advance()
      return
    }
    if(age<.85||space||paused){
      if(ghost){
        clearGhost()
        ghostPlayed=true
      }
      ring(null)
      guide.setAttribute('d','')
      nextCrack.setAttribute('d','')
      clearTiming()
      pulseEl.setAttribute('d','')
      return tools.hide()
    }
    if(stage===2){
      const z=active(),st=z.goldState
      if(st)breathTick(z,dt)
    }
    updateGhost(dt)
    draw()
  }
  step.strokeActive=()=>hand!=null
  return step
}
