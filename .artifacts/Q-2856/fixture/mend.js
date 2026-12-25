import {meter,pulse,ring,tip,showVerb,hideVerb} from './meter.js'
import {sound} from './finish-audio.js'
import {shareCorners} from './finish.js'
export {prepare,finish} from './finish.js'
import * as T from 'three'
import {physics,depth} from './physics/drop.js'
import {contact} from './light.js'
import {unlock,click} from './click.js'
import {TwistTracker,twistDelta,clearOfFinger} from './touch-twist.js'

const V=T.Vector3,Q=T.Quaternion
const down=new V(0,-1,0)
const bowlFit={radius:.0027,tolerance:4,angles:[35,-45,25,-30,40,-20,50],
  slots:[[-.132,-.008],[.134,.094],[.145,0],[.133,-.102],[0,-.119],[-.145,-.108],[-.132,.094]]}
// A finger hides what it touches. On touch the piece hangs this far above it, and a
// piece let go near its place hovers there, so a finger anywhere can turn it.
const FINGER_LIFT=118,PARK_RANGE=.034
const blend=t=>T.MathUtils.smoothstep(t,0,1)
const ease=(dt,rate)=>1-Math.exp(-dt*rate)

// Blender alternates glaze and exposed clay throughout each non-indexed mesh.
function batch(geometry){
  const faces=[[],[]]
  for(const {start,count,materialIndex} of geometry.groups)
    for(let j=start;j<start+count;j++)faces[materialIndex].push(j)
  geometry.clearGroups()
  geometry.setIndex(faces[0].concat(faces[1]))
  geometry.addGroup(0,faces[0].length,0)
  geometry.addGroup(faces[0].length,faces[1].length,1)
}

export async function mend({scene,bowl,camera,canvas,pivot,autoJoin=false,fit=bowlFit,story=null}){
  const {label,slots,angles,outlines,radius,tolerance}=fit
  const plum=slots.length===9&&!!outlines
  const failedReturnDuration=plum ? .2 : .44
  const pieces=bowl.children.filter(m=>m.isMesh).sort((a,b)=>a.name.localeCompare(b.name)).map((mesh,i)=>{
    const seat=mesh.position.clone().add(bowl.position)
    const [x,z]=slots[i]
    const home=new V(x,0,z)
    if(!mesh.userData.hullPositions){
      batch(mesh.geometry)
      mesh.geometry.applyQuaternion(mesh.quaternion)
      shareCorners(mesh.geometry)
      mesh.quaternion.identity()
    }
    const normal=seat.clone().normalize()
    const rest=outlines?new Q():new Q().setFromUnitVectors(i===3 ? normal.negate() : normal,down)
    rest.premultiply(new Q().setFromAxisAngle(new V(0,1,0),i*1.13))
    const shadow=contact(scene,x,.0051,z,.112,.095,.66)
    const foot=contact(scene,x,.00515,z,.068,.054,.68)
    let outline
    if(outlines){
      outline=new T.LineLoop(new T.BufferGeometry().setFromPoints(outlines[i]),
        new T.LineBasicMaterial({color:0xffd58a,transparent:true,opacity:.43,depthTest:false,depthWrite:false}))
      outline.name='Target_'+(i+1)
      outline.renderOrder=3
      pivot.add(outline)
      foot.scale.setScalar(.85)
      shadow.scale.setScalar(.74)
    }else if(i===5||i===2){foot.scale.setScalar(.45);shadow.scale.setScalar(.6)}
    shadow.name='Shade_'+(i+1)
    foot.name='Foot_'+(i+1)
    return {mesh,seat,home,rest,angle:angles[i],shadow,foot,outline,id:i+1,restSaved:true}
  })
  for(const p of pieces)scene.add(p.mesh)
  const sim=await physics(pieces,{anchorAngleTolerance:plum ? .028 : .014,...(plum?{settleDampDelay:.18,settleAngularDamping:1000,settleLinearDamping:400}:{})})
  story?.bindPieces?.(pieces,sim)
  const ray=new T.Raycaster(),plane=new T.Plane(),forward=new V()
  const cursor=new T.Vector2()
  function aim(x,y){
    cursor.set(2*x/innerWidth-1,1-2*y/innerHeight)
    ray.setFromCamera(cursor,camera)
  }
  const worldSeat=p=>p.seat.clone().applyQuaternion(pivot.quaternion).add(pivot.position)
  const toScreen=v=>{
    const u=v.clone().project(camera)
    return [(u.x+1)*innerWidth/2,(1-u.y)*innerHeight/2]
  }
  const axis=new V(),orientation=new Q()
  const fitLayout=fit.layout??fit.label??'bowl'
  const fits=[]
  let count=0
  if(autoJoin){
    for(const p of pieces){
      p.body.setEnabled(false)
      p.state='joined'
      p.mesh.position.copy(p.seat)
      p.mesh.quaternion.identity()
      pivot.add(p.mesh)
      p.shadow.visible=false
      p.foot.visible=false
    }
    count=pieces.length
    for(let i=0;i<pieces.length;i++)fits[i]=0
  }
  const finger=globalThis.matchMedia?.('(pointer:coarse)').matches
  const show=detail=>meter('Fit   '+count+' / '+pieces.length,count/pieces.length,
    outlines?(label??'Plum dish')+' · Match the outline':'Drag to match the outline',
    detail??(finger?'Drag a piece near its place and let go. Then circle anywhere to turn it.':outlines?'Hover to find a home. Drag and turn with the wheel.':'Wheel to turn while holding'))
  let storyShown=!story
  if(storyShown)show()
  const turnButton=globalThis.document?.querySelector?.('#turn-plate')
  let plateTurn=false
  turnButton?.addEventListener?.('click',()=>{
    plateTurn=!plateTurn
    turnButton.setAttribute('aria-pressed',String(plateTurn))
  })
  let drag,parked=null,pointer=null,prompt=false,lastAction=performance.now()
  const twist=new TwistTracker()
  const fitReleaseListeners=new Set()
  function emitFitRelease(){
    for(const listener of fitReleaseListeners)listener(snapshotFitState())
  }
  const verbPoint=()=>{
    if(parked){const [x,y]=toScreen(worldSeat(parked));return {x,y:Math.min(innerHeight-60,y+130)}}
    if(pointer)return pointer
    const p=pieces.find(p=>p.state==='loose')
    if(p){const [x,y]=toScreen(p.mesh.position);return {x,y}}
    return {x:innerWidth/2,y:innerHeight/2}
  }
  const promptVerb=()=>{
    if(count===pieces.length)return
    prompt=true
    showVerb(parked?'Circle to turn':drag?(drag.ready?'Release':Math.abs(drag.p.angle)>tolerance?'Turn':'Move closer'):'Drag',verbPoint())
  }
  const settlePrompt=()=>{
    if(!prompt)return
    prompt=false
    hideVerb()
  }
  if(storyShown)promptVerb()
  function segmentDistance(x,y,ax,ay,bx,by){
    const dx=bx-ax,dy=by-ay
    const u=T.MathUtils.clamp(((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy||1),0,1)
    return Math.hypot(x-ax-u*dx,y-ay-u*dy)
  }
  function triangleDistance(x,y,xy){
    const [ax,ay,bx,by,cx,cy]=xy
    const side=(x1,y1,x2,y2)=>(x-x1)*(y2-y1)-(y-y1)*(x2-x1)
    const a=side(ax,ay,bx,by),b=side(bx,by,cx,cy),c=side(cx,cy,ax,ay)
    if(!((a<0||b<0||c<0)&&(a>0||b>0||c>0)))return 0
    return Math.min(segmentDistance(x,y,ax,ay,bx,by),segmentDistance(x,y,bx,by,cx,cy),segmentDistance(x,y,cx,cy,ax,ay))
  }
  function outlineDistance(mesh,x,y){
    mesh.updateWorldMatrix(true,false)
    const pos=mesh.geometry.attributes.position,index=mesh.geometry.index?.array
    const count=index?index.length:pos.count
    const v=new T.Vector3(),xy=[]
    let best=Infinity
    for(let k=0;k<count;k+=3){
      xy.length=0
      for(let j=0;j<3;j++){
        const id=index?index[k+j]:k+j
        v.fromBufferAttribute(pos,id).applyMatrix4(mesh.matrixWorld).project(camera)
        xy.push((v.x+1)*innerWidth/2,(1-v.y)*innerHeight/2)
      }
      best=Math.min(best,triangleDistance(x,y,xy))
      if(!best)break
    }
    return best
  }
  function nearestLoose(e){
    let best=null,nearest=24
    for(const p of pieces){
      if(p.state!=='loose')continue
      const d=outlineDistance(p.mesh,e.clientX,e.clientY)
      if(d<=nearest){nearest=d;best=p}
    }
    return best
  }
  function underPointer(e){
    aim(e.clientX,e.clientY)
    const hit=ray.intersectObjects(pieces.map(p=>p.mesh),false)[0]
    const direct=pieces.find(p=>p.mesh===hit?.object)
    return direct??(e.pointerType==='touch'?nearestLoose(e):undefined)
  }
  function highlight(active){
    for(const p of pieces){
      p.outline.material.color.setHex(p===active?0x93ffde:0xffd58a)
      p.outline.material.opacity=p===active?1:.43
    }
  }
  function pick(e){
    pointer={x:e.clientX,y:e.clientY}
    if(story){
      unlock()
      if(story.tap?.(e)){
        e.stopImmediatePropagation()
        return
      }
    }
    if(drag){
      if(e.pointerType==='touch'&&e.button===0){
        const primary=drag.touches.get(drag.id)
        const point={x:e.clientX,y:e.clientY}
        if(primary&&twist.begin(drag.id,e.pointerId,primary,point)){
          e.stopImmediatePropagation()
          drag.touches.set(e.pointerId,point)
          canvas.setPointerCapture(e.pointerId)
        }
      }
      return
    }
    if(e.button!==0||!e.isPrimary)return
    const p=underPointer(e)
    const touch=e.pointerType==='touch'
    if(parked&&(plateTurn||!p||p===parked||p.state!=='loose'))return circle(e)
    if(plateTurn)return
    if(!p||p.state!=='loose')return
    // Another shard may lie where the finger starts its circle. The movement tells which one is meant.
    if(parked&&touch){
      circle(e)
      drag.other={p,x:e.clientX,y:e.clientY}
      return
    }
    if(parked)letGo(parked,false)
    hold(e,p,touch)
  }
  function hold(e,p,touch){
    e.stopImmediatePropagation()
    lastAction=performance.now()
    settlePrompt()
    canvas.setPointerCapture(e.pointerId)
    unlock()
    const [x,y]=toScreen(p.mesh.position)
    drag={p,id:e.pointerId,x,y,startX:x,startY:y,dx:x-e.clientX,dy:y-e.clientY,touch,lift:0,touches:new Map([[e.pointerId,{x:e.clientX,y:e.clientY}]])}
    p.state='held'
    p.body.setEnabled(false)
    p.age=0
    p.pick=e.timeStamp
    p.initial=p.mesh.quaternion.angleTo(pivot.quaternion)
    p.response=null
    p.hinted=null
    p.ghost=new T.Mesh(p.mesh.geometry,new T.MeshBasicMaterial({color:0xc4fcef,transparent:true,opacity:.17,depthWrite:false}))
    const edge=new T.LineSegments(new T.EdgesGeometry(p.mesh.geometry,48),
      new T.LineBasicMaterial({color:0xffd58a,transparent:true,opacity:.8,depthTest:false}))
    edge.renderOrder=4
    p.ghost.add(edge)
    p.ghost.position.copy(p.seat)
    pivot.add(p.ghost)
  }
  // One finger, anywhere on the screen, moves around the hovering piece like a potter's wheel.
  function circle(e){
    e.stopImmediatePropagation()
    canvas.setPointerCapture(e.pointerId)
    const p=parked,[x,y]=toScreen(worldSeat(p))
    settlePrompt()
    drag={p,id:e.pointerId,x,y,startX:x-20,startY:y,dx:0,dy:0,touch:true,lift:0,around:Math.atan2(e.clientY-y,e.clientX-x),touches:new Map()}
  }
  function turn(degrees){
    const p=drag.p
    p.angle=T.MathUtils.euclideanModulo(p.angle+degrees+180,360)-180
    lastAction=performance.now()
    follow(p,0)
  }
  canvas.addEventListener('wheel',e=>{
    if(!drag)return
    e.stopImmediatePropagation()
    e.preventDefault()
    turn(Math.sign(e.deltaY)*5)
  },{capture:true,passive:false})
  canvas.addEventListener('contextmenu',e=>e.preventDefault())
  canvas.addEventListener('dblclick',e=>{if(drag||count===pieces.length)e.stopImmediatePropagation()},true)
  function move(e){
    pointer={x:e.clientX,y:e.clientY}
    if(outlines&&!drag&&count<pieces.length)return highlight(underPointer(e))
    if(!drag||(e.pointerId!==drag.id&&!twist.handles(e.pointerId)))return
    e.stopImmediatePropagation()
    lastAction=performance.now()
    if(drag.touches.has(e.pointerId))drag.touches.set(e.pointerId,{x:e.clientX,y:e.clientY})
    if(drag.other){
      const {p,x:fromX,y:fromY}=drag.other,[x,y]=toScreen(worldSeat(drag.p))
      const mx=e.clientX-fromX,my=e.clientY-fromY,far=Math.hypot(fromX-x,fromY-y)||1
      if(Math.hypot(mx,my)<14)return
      const out=Math.abs(mx*(fromX-x)+my*(fromY-y))/far,round=Math.abs(mx*(fromY-y)-my*(fromX-x))/far
      drag.other=null
      if(out>round){
        letGo(drag.p,false)
        hold({clientX:fromX,clientY:fromY,pointerId:e.pointerId,timeStamp:e.timeStamp,stopImmediatePropagation(){}},p,true)
        return move(e)
      }
    }
    if(drag.around!=null){
      const [x,y]=toScreen(worldSeat(drag.p)),next=Math.atan2(e.clientY-y,e.clientX-x)
      // Close to the centre a small slip would spin the piece.
      if(Math.hypot(e.clientX-x,e.clientY-y)>24)turn(-T.MathUtils.radToDeg(twistDelta(drag.around,next)))
      drag.around=next
      return
    }
    if(e.pointerId===drag.id){
      if(e.buttons&2){
        turn(e.movementX*.65)
        drag.dx=drag.x-e.clientX
        drag.dy=drag.y-e.clientY
        return
      }
      drag.x=e.clientX+drag.dx
      drag.y=e.clientY+drag.dy
    }
    if(twist.active()){
      const primary=drag.touches.get(drag.id),secondary=drag.touches.get(twist.secondaryId)
      if(primary&&secondary){
        const degrees=twist.rotate(e.pointerId,primary,secondary)
        if(degrees)turn(-degrees)
      }
    }
  }
  function release(e){
    if(!drag)return
    if(e.pointerId!=null&&e.pointerId!==drag.id){
      if(drag.touches.has(e.pointerId)){
        e.stopImmediatePropagation()
        drag.touches.delete(e.pointerId)
        twist.end(e.pointerId)
      }
      return
    }
    const {p}=drag
    if(e.type==='pointerup'){
      move(e)
      follow(p,0)
    }
    const good=e.type==='pointerup'&&drag.ready
    // A broken-off circle leaves the piece where it hovers.
    if(!good&&drag.touch&&(drag.around!=null||e.type==='pointerup'&&p.range<=PARK_RANGE))return park(p)
    letGo(p,good)
  }
  function park(p){
    parked=p
    lastAction=performance.now()
    drag.touches.clear()
    twist.end(drag.id)
    drag=null
    ring(null)
    show('Circle anywhere to turn it')
    prompt=true
    promptVerb()
  }
  function letGo(p,good){
    const id=drag?.id
    parked=null
    if(good){
      p.fitError=.5*(p.range/radius+Math.abs(p.angle)/tolerance)
      fits[p.id-1]=p.fitError
      p.mesh.scale.setScalar(1-p.fitError*.018)
    }else sound(0)
    pulse(good)
    ring(null)
    show(good?'Fitted':'Match both the centre and turn')
    if(!good){
      const [x,y]=toScreen(worldSeat(p))
      tip('miss',finger?'Let go closer to its place':'Match the centre and turn',{x,y})
    }
    settlePrompt()
    lastAction=performance.now()
    drag?.touches.clear()
    twist.end(id)
    drag=null
    pivot.remove(p.ghost)
    p.ghost.material.dispose()
    const [edge]=p.ghost.children
    edge.geometry.dispose()
    edge.material.dispose()
    p.ghost=null
    p.state=good?'seating':'returning'
    p.from=p.mesh.position.clone()
    p.q=p.mesh.quaternion.clone()
    p.age=0
    p.releaseError=p.range
    p.offset=p.from.clone().sub(worldSeat(p)).applyQuaternion(pivot.quaternion.clone().invert())
    p.release=performance.now()
    if(!good)p.restSaved=false
    emitFitRelease()
  }
  canvas.addEventListener('pointerdown',pick,true)
  canvas.addEventListener('pointermove',move,true)
  for(const event of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(event,release,true)
  window.addEventListener('blur',release)
  // Hovering over its place: held by nothing, drawn towards the middle, turning with the circle.
  function hover(p,dt){
    const m=p.mesh,target=worldSeat(p)
    p.range*=Math.exp(-dt*11)
    camera.getWorldDirection(forward)
    axis.set(0,0,1).applyQuaternion(camera.quaternion)
    orientation.setFromAxisAngle(axis,T.MathUtils.degToRad(p.angle)).multiply(pivot.quaternion)
    m.quaternion.slerp(orientation,ease(dt,28))
    m.position.lerp(target.addScaledVector(forward,-.012),ease(dt,11))
    const ready=p.range<=radius&&Math.abs(p.angle)<=tolerance
    if(drag)drag.ready=ready
    const edge=p.ghost.children[0].material
    edge.color.setHex(ready?0x93ffde:0xffd58a)
    p.ghost.material.opacity=ready?.58:.22
  }
  function follow(p,dt){
    if(parked===p){
      if(!dt)drag.ready=p.range<=radius&&Math.abs(p.angle)<=tolerance
      return dt?hover(p,dt):undefined
    }
    const m=p.mesh,target=worldSeat(p)
    // Rise out from under the finger in the first tenth of a second.
    if(drag.touch)drag.lift+=(FINGER_LIFT-drag.lift)*(dt?ease(dt,18):0)
    const off=clearOfFinger(drag.lift)
    aim(drag.x+off.x,drag.touch?Math.max(48,drag.y+off.y):drag.y)
    camera.getWorldDirection(forward)
    plane.setFromNormalAndCoplanarPoint(forward,target)
    const point=ray.ray.intersectPlane(plane,new V())
    const dist=point.distanceTo(target)
    const moved=Math.hypot(drag.x-drag.startX,drag.y-drag.startY)>6
    const aligned=Math.abs(p.angle)<=tolerance
    drag.ready=moved&&dist<=radius&&aligned
    p.range=dist
    const height=Math.max(0,.115-point.y)*(1-blend((.075-dist)/.062))
    axis.set(0,0,1).applyQuaternion(camera.quaternion)
    orientation.setFromAxisAngle(axis,T.MathUtils.degToRad(p.angle)).multiply(pivot.quaternion)
    m.quaternion.slerp(orientation,dt?ease(dt,28):1)
    const lift=Math.max(height,.005+depth(p,m.quaternion)-point.y,.003)
    m.position.copy(point).addScaledVector(ray.ray.direction,-lift/Math.max(.25,-ray.ray.direction.y))
    const [x,y]=toScreen(target)
    ring({x,y},drag.ready,Math.max(1,toScreen(target.clone().addScaledVector(new V(1,0,0).applyQuaternion(camera.quaternion),radius))[0]-x))
    const edge=p.ghost.children[0].material
    edge.color.setHex(drag.ready?0x93ffde:0xffd58a)
    edge.opacity=dist<.014?1:.56
    const mm=outlines?(dist*1000).toFixed(1):Math.ceil(dist*1000)
    const degrees=outlines?p.angle.toFixed(1):Math.round(p.angle)
    show(drag.ready?'Release to seat':mm+' mm   /   '+degrees+'\u00b0   /   '+(drag.touch?'Let go near its place':'Wheel to turn'))
    if(dt>0)p.response??=performance.now()-p.pick
    if(m.quaternion.angleTo(pivot.quaternion)<.1)p.hinted??=performance.now()-p.pick
    p.ghost.material.opacity=drag.ready?.58:.22
  }
  function animate(p){
    const good=p.state==='seating'
    const t=Math.min(1,p.age/(good ? .225 : failedReturnDuration))
    const end=good?worldSeat(p):p.home.clone()
    if(!good)end.y=.03+depth(p,p.rest)
    if(good)p.mesh.position.copy(end).addScaledVector(p.offset.clone().applyQuaternion(pivot.quaternion),1-blend(t))
    else p.mesh.position.lerpVectors(p.from,end,blend(t))
    p.mesh.quaternion.slerpQuaternions(p.q,good?pivot.quaternion:p.rest,blend(t))
    if(!good){
      const clearance=Math.max(0,.112-Math.max(p.from.y,end.y))
      p.mesh.position.y+=clearance*Math.sin(Math.PI*t)
      p.mesh.position.y=Math.max(p.mesh.position.y,.005+depth(p,p.mesh.quaternion))
    }
    if(t<1)return
    if(!good)return sim.drop(p,.025)
    p.state='joined'
    count++
    if(!drag)show()
    pivot.add(p.mesh)
    p.mesh.position.copy(p.seat)
    p.mesh.quaternion.identity()
    p.join=performance.now()
    p.sound=click()
    p.audioDelay=performance.now()-p.join
  }
  function tick(dt){
    story?.(dt)
    sim.step(dt)
    for(const p of pieces){
      p.age+=dt
      if(p.state==='loose'&&p.settled!=null&&!p.restSaved){
        p.restSaved=true
        emitFitRelease()
      }
      if(p.outline)p.outline.visible=p.state==='loose'||p.state==='returning'
      if(p.state==='held')follow(p,dt)
      if(['seating','returning'].includes(p.state))animate(p)
      p.foot.visible=p.state==='loose'&&!!p.settled
      if(p.foot.visible&&p.low){
        p.foot.position.x=p.low.x
        p.foot.position.z=p.low.z
      }
      p.shadow.visible=p.state!=='joined'
      if(p.shadow.visible){
        p.shadow.position.x=p.mesh.position.x
        p.shadow.position.z=p.mesh.position.z
        p.shadow.material.opacity=.48*Math.exp(-p.mesh.position.y*26)
      }
    }
    if(!storyShown&&!story.holdsPieces()){
      storyShown=true
      show()
      promptVerb()
    }
    if(count===pieces.length){
      settlePrompt()
      if(turnButton)turnButton.hidden=true
    }
    else if(prompt)promptVerb()
    else if(performance.now()-lastAction>5000)promptVerb()
    return pieces.filter(p=>p.state==='joined').length
  }
  if(import.meta.env?.DEV)window.readMend=()=>pieces.map(p=>({
    id:p.id,position:p.mesh.getWorldPosition(new V()).toArray(),rotation:p.mesh.getWorldQuaternion(new Q()).toArray(),state:p.state,seat:toScreen(worldSeat(p)),xy:toScreen(p.mesh.getWorldPosition(new V())),
    gap:p.state==='joined'?null:p.mesh.position.y-depth(p,p.mesh.quaternion)-.005,
    wobble:p.wobble,touch:p.firstTouch,rock:p.rock,settled:p.settled,initial:p.initial,response:p.response,hinted:p.hinted,
    range:p.range,angle:p.angle,ready:drag?.p===p&&drag.ready,fitError:p.fitError,error:p.releaseError,fit:p.join-p.release,sound:p.sound,audioDelay:p.audioDelay
  }))
  function snapshotFitState(){
    const seatedIds=[],seatedErrors=Array(pieces.length).fill(null),poses=Array(pieces.length).fill(null),states=[]
    for(const p of pieces){
      const error=fits[p.id-1]
      const seated=p.state==='joined'||error!=null
      states[p.id-1]=p.state
      if(seated){
        seatedIds.push(p.id)
        seatedErrors[p.id-1]=error??p.fitError??0
      }else if(p.state==='loose'&&p.settled!=null){
        poses[p.id-1]=[...p.mesh.position.toArray(),...p.mesh.quaternion.toArray(),p.settled]
      }else{
        const home=p.home.clone()
        home.y=.005+depth(p,p.rest)
        poses[p.id-1]=[...home.toArray(),...p.rest.toArray(),0]
      }
    }
    return {version:1,layout:fitLayout,total:pieces.length,seatedIds,seatedErrors,poses,states}
  }
  function lowPoint(p){
    if(!p.vertices)return null
    const low=new V(),v=new V()
    let n=0
    if(p.vertices instanceof Float32Array){
      for(let i=0;i<p.vertices.length;i+=3){
        v.set(p.vertices[i],p.vertices[i+1],p.vertices[i+2]).applyQuaternion(p.mesh.quaternion).add(p.mesh.position)
        if(v.y<.007){low.add(v);n++}
      }
    }else for(const vertex of p.vertices){
      v.copy(vertex).applyQuaternion(p.mesh.quaternion).add(p.mesh.position)
      if(v.y<.007){low.add(v);n++}
    }
    return n?low.divideScalar(n):null
  }
  function restoreFitState(state){
    if(!state||state.version!==1||state.total!==pieces.length)throw Error('unsupported fit resume state')
    if(state.layout&&state.layout!==fitLayout)throw Error('fit resume layout mismatch')
    count=0
    fits.length=0
    for(const p of pieces){
      const index=p.id-1,error=state.seatedErrors?.[index],seated=state.seatedIds?state.seatedIds.includes(p.id):error!=null
      if(seated){
        const fitError=error??0
        fits[index]=fitError
        count++
        p.fitError=fitError
        p.body.setEnabled(false)
        p.state='joined'
        p.mesh.scale.setScalar(1-fitError*.018)
        pivot.add(p.mesh)
        p.mesh.position.copy(p.seat)
        p.mesh.quaternion.identity()
        p.shadow.visible=false
        p.foot.visible=false
        continue
      }
      const pose=state.poses?.[index]
      scene.add(p.mesh)
      p.state='loose'
      p.mesh.scale.setScalar(1)
      if(pose){
        p.mesh.position.fromArray(pose.slice(0,3))
        p.mesh.quaternion.fromArray(pose.slice(3,7))
        p.settled=pose[7]??0
      }else{
        p.mesh.position.copy(p.home)
        p.mesh.position.y=.005+depth(p,p.rest)
        p.mesh.quaternion.copy(p.rest)
        p.settled=0
      }
      p.body.setEnabled(true)
      p.body.setTranslation(p.mesh.position,true)
      p.body.setRotation(p.mesh.quaternion,true)
      p.body.setLinvel({x:0,y:0,z:0},true)
      p.body.setAngvel({x:0,y:0,z:0},true)
      p.elapsed=p.settled
      p.age=0
      p.anchor={pos:p.mesh.position.clone(),q:p.mesh.quaternion.clone(),time:p.elapsed}
      p.low=lowPoint(p)
      p.foot.visible=!!p.settled
      p.shadow.visible=true
      p.restSaved=true
      p.body.sleep()
    }
    if(!drag)show()
  }
  const up=new V(),prev=new Q()
  let mask=-1,bottom
  tick.snapshotFitState=snapshotFitState
  tick.restoreFitState=restoreFitState
  tick.onFitRelease=listener=>{
    if(typeof listener!=='function')throw Error('fit release listener must be a function')
    fitReleaseListeners.add(listener)
    return()=>fitReleaseListeners.delete(listener)
  }
  tick.fits=fits
  tick.total=pieces.length
  tick.dragging=()=>!!drag
  tick.turnPlate=()=>plateTurn
  // On touch the view leans in from the moment a piece is carried until it is home.
  tick.closeUp=()=>!!parked||!!drag?.touch&&Math.hypot(drag.x-drag.startX,drag.y-drag.startY)>6
  tick.base=q=>{
    const next=pieces.reduce((bits,p)=>(outlines||['joined','seating','held'].includes(p.state))?bits|(1<<p.id):bits,0)
    if(mask===next&&prev.equals(q))return bottom
    prev.copy(q)
    mask=next
    up.copy(down).applyQuaternion(q.clone().invert())
    bottom=next ? -Infinity : .042075
    for(const p of pieces)if(mask&(1<<p.id))
      bottom=Math.max(bottom,.005+up.dot(p.seat)+depth(p,q))
    return bottom
  }
  return tick
}
