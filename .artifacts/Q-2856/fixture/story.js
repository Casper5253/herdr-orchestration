import * as T from 'three'
import {RoundedBoxGeometry} from 'three/addons/geometries/RoundedBoxGeometry.js'
import {click,audioContext as ac,soften} from './click.js'

import defaultVisit from './visits/noor.js'
import {settleVisit,startTomorrow} from './visit-day.js'
export {storySteps} from './visits/noor.js'

function knock(){
  if(!ac)return
  const at=ac.currentTime
  const tone=ac.createOscillator(),gain=ac.createGain()
  tone.type='sine'
  tone.frequency.setValueAtTime(172,at)
  tone.frequency.exponentialRampToValueAtTime(118,at+.09)
  gain.gain.setValueAtTime(.0001,at)
  gain.gain.linearRampToValueAtTime(.032,at+.008)
  gain.gain.exponentialRampToValueAtTime(.0001,at+.13)
  const mix=ac.createGain()
  soften(mix,1200)
  tone.connect(gain).connect(mix)
  tone.start(at)
  tone.stop(at+.14)
}

const clamp=T.MathUtils.clamp,smooth=t=>T.MathUtils.smoothstep(t,0,1)
const easeOut=t=>1-Math.pow(1-t,3)
const V=T.Vector3,Q=T.Quaternion
// Long enough for one calm turn of the finished dish and a look at the score.
const goodbyeSeconds=7
const jarKey='kintsugi.noor.buttons',jarColorKey='kintsugi.noor.buttonColors'

function knitBump(){
  const size=64,data=new Uint8Array(size*size*4)
  for(let y=0;y<size;y++)for(let x=0;x<size;x++){
    const i=(y*size+x)*4
    const rib=Math.sin(x*Math.PI/2)*34+Math.sin((x+y)*Math.PI/4)*18
    const purl=Math.sin(y*Math.PI/3)*10
    const v=Math.round(128+rib+purl)
    data[i]=data[i+1]=data[i+2]=v
    data[i+3]=255
  }
  const texture=new T.DataTexture(data,size,size)
  texture.wrapS=texture.wrapT=T.RepeatWrapping
  texture.repeat.set(7,3)
  texture.needsUpdate=true
  return texture
}

function clothMaterial(map){
  const weave=map?.clone?.()??null
  if(weave){
    weave.repeat.set(12,7)
    weave.needsUpdate=true
  }
  return new T.MeshStandardMaterial({color:0x8f302b,roughness:.97,map:weave,bumpMap:knitBump(),bumpScale:.0026,side:T.DoubleSide})
}

function bundleGeometry(){
  const rings=12,segments=72,positions=[],uvs=[],indices=[]
  for(let r=0;r<=rings;r++)for(let j=0;j<=segments;j++){
    const rn=r/rings,theta=j/segments*Math.PI*2
    const c=Math.cos(theta),sn=Math.sin(theta)
    const square=1/Math.max(Math.abs(c),Math.abs(sn),.001)
    const rounded=1+(square-1)*.64
    const uneven=1+(.045*Math.sin(theta*3+.7)+.024*Math.sin(theta*7-1.2))*rn*rn
    const radius=.078*rounded*uneven*rn
    const x=c*radius,z=sn*radius*.82
    const fold=(Math.sin(theta*9+rn*4.8)*.0042+Math.sin(theta*5-rn*6.5)*.0022)*Math.sin(Math.PI*rn)
    const poke=.010*Math.exp(-((x-.026)**2+(z-.006)**2)/.000105)
    const y=.003+.041*(1-Math.pow(rn,1.55))+fold+poke-.006*Math.pow(rn,7)
    positions.push(x,y,z)
    uvs.push(.5+x/.18,.5+z/.16)
  }
  for(let r=0;r<rings;r++)for(let j=0;j<segments;j++){
    const a=r*(segments+1)+j,b=a+1,c=a+segments+1,d=c+1
    indices.push(a,c,b,b,c,d)
  }
  const geometry=new T.BufferGeometry()
  geometry.setAttribute('position',new T.Float32BufferAttribute(positions,3))
  geometry.setAttribute('uv',new T.Float32BufferAttribute(uvs,2))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  return geometry
}

function openGeometry(width=.158,height=.148){
  const geometry=new T.PlaneGeometry(width,height,36,30)
  geometry.rotateX(-Math.PI/2)
  const pos=geometry.attributes.position
  for(let i=0;i<pos.count;i++){
    let x=pos.getX(i),z=pos.getZ(i)
    const edge=Math.max(Math.abs(x)/(width/2),Math.abs(z)/(height/2))
    const wave=Math.sin(z*91+x*23)*.0022+Math.sin(x*117-z*41)*.0015
    x+=wave*edge
    z+=Math.sin(x*83-z*37)*.0020*edge
    const crease=Math.pow(Math.abs(Math.sin((x+z)*36)),5)*.0012
    const y=.00310+Math.abs(Math.sin(x*46))*.0007+Math.abs(Math.sin(z*68+x*17))*.0009+Math.abs(Math.cos((x-z)*54))*.00045+crease
    pos.setXYZ(i,x,y,z)
  }
  geometry.computeVertexNormals()
  return geometry
}

function earGeometry(length,side){
  const geometry=new T.ConeGeometry(.016,length,16,14)
  const pos=geometry.attributes.position
  for(let i=0;i<pos.count;i++){
    // Gathered at the knot, plump halfway, soft point, and drooping under its own weight.
    const t=pos.getY(i)/length+.5,a=Math.atan2(pos.getZ(i),pos.getX(i))
    const cap=Math.hypot(pos.getX(i),pos.getZ(i))<1e-6
    const r=cap?0:.0135*Math.pow(Math.sin(Math.PI*(.14+.86*t)),.75)
    pos.setXYZ(i,Math.cos(a)*r+side*.026*t*t,pos.getY(i),Math.sin(a)*r*.55+.0012*Math.sin(t*9))
  }
  geometry.computeVertexNormals()
  return geometry
}

function makeBundle(material,accent){
  const bundle=new T.Group()
  const body=new T.Mesh(bundleGeometry(),material)
  const detailMaterial=material.clone()
  detailMaterial.color.set(accent)
  const knot=new T.Mesh(new T.SphereGeometry(1,20,12),detailMaterial)
  knot.scale.set(.0125,.0105,.0115)
  knot.position.set(0,.052,.003)
  knot.rotation.set(.2,.4,.1)
  const leftEnd=new T.Mesh(earGeometry(.058,-1),detailMaterial)
  leftEnd.position.set(-.018,.064,.002)
  leftEnd.rotation.set(-.10,.08,.95)
  const rightEnd=new T.Mesh(earGeometry(.065,1),detailMaterial)
  rightEnd.position.set(.018,.064,.002)
  rightEnd.rotation.set(-.10,-.08,-.88)
  bundle.scale.setScalar(1.3)
  bundle.add(body,knot,leftEnd,rightEnd)
  bundle.traverse(mesh=>{if(mesh.isMesh)mesh.castShadow=mesh.receiveShadow=true})
  return {bundle,knot,leftEnd,rightEnd}
}

function makeScarf(material,accent){
  const {bundle,knot,leftEnd,rightEnd}=makeBundle(material,accent)
  const flat=new T.Group()
  const cloth=new T.Mesh(openGeometry(),material)
  cloth.position.y=.0005
  flat.add(cloth)
  const fringeMaterial=material.clone()
  fringeMaterial.bumpScale=.0007
  for(const side of [-1,1])for(let i=0;i<9;i++){
    const fringe=new T.Mesh(new T.BoxGeometry(.0012,.0008,.008),fringeMaterial)
    fringe.position.set(side*.080,.0034,(i-4)*.014)
    fringe.rotation.y=side*(.15+(i%3)*.05)
    flat.add(fringe)
  }
  flat.traverse(mesh=>{
    if(mesh.isMesh)mesh.castShadow=mesh.receiveShadow=true
  })
  const folded=new T.Group()
  for(const [i,scale] of [[0,[.060,.0048,.045]],[1,[.052,.004,.038]]].map(x=>x)){
    const layer=new T.Mesh(new RoundedBoxGeometry(scale[0],scale[1],scale[2],4,.0019),material)
    layer.position.y=.0005+i*.0038
    layer.rotation.y=i*.12
    folded.add(layer)
  }
  for(let i=0;i<7;i++){
    const fringe=new T.Mesh(new T.BoxGeometry(.001,.0007,.006),fringeMaterial)
    fringe.position.set(-.031,.004,(i-3)*.005)
    folded.add(fringe)
  }
  folded.visible=false
  flat.visible=false
  return {bundle,flat,folded,knot,leftEnd,rightEnd}
}

function buttonGeometry(){
  const shape=new T.Shape()
  shape.absarc(0,0,.009,0,Math.PI*2,false)
  for(const x of [-.0027,.0027])for(const y of [-.0027,.0027]){
    const hole=new T.Path()
    hole.absarc(x,y,.00115,0,Math.PI*2,true)
    shape.holes.push(hole)
  }
  const geometry=new T.ExtrudeGeometry(shape,{depth:.003,bevelEnabled:true,bevelThickness:.00055,bevelSize:.00055,bevelSegments:2,curveSegments:32})
  geometry.center()
  geometry.rotateX(-Math.PI/2)
  geometry.computeVertexNormals()
  return geometry
}

function buttonMaterial(color,pits){
  return new T.MeshStandardMaterial({color,roughness:.48,metalness:0,bumpMap:pits??null,bumpScale:.00022})
}

function makeJar(){
  const group=new T.Group()
  const glass=new T.MeshPhysicalMaterial({color:0xd8eef0,roughness:.06,metalness:0,transparent:true,opacity:.24,transmission:.45,thickness:.002,side:T.DoubleSide})
  const wall=new T.Mesh(new T.CylinderGeometry(.018,.015,.034,36,1,true),glass)
  wall.position.y=.017
  const bottom=new T.Mesh(new T.CylinderGeometry(.015,.015,.0015,36),glass)
  bottom.position.y=.001
  const rim=new T.Mesh(new T.TorusGeometry(.018,.00115,8,36),glass)
  rim.position.y=.034
  rim.rotation.x=Math.PI/2
  group.add(wall,bottom,rim)
  group.traverse(mesh=>{
    if(mesh.isMesh)mesh.castShadow=mesh.receiveShadow=true
  })
  return group
}

function storyElement(id){
  const document=globalThis.document
  if(!document?.createElement)return null
  const node=document.createElement(id==='story-choice'?'a':'div')
  node.id=id
  document.body?.append?.(node)
  return node
}

function storyLine(){
  const node=storyElement('story-line')
  if(!node)return null
  const document=globalThis.document
  const main=document.createElement('div')
  const small=document.createElement('div')
  small.className='story-small'
  node.append?.(main,small)
  return {node,main,small}
}

function readJarCount(){
  try{return Math.max(0,Math.min(4,Number(globalThis.localStorage?.getItem?.(jarKey)??0)||0))}
  catch{return 0}
}
function readJarColors(count){
  try{
    const parsed=JSON.parse(globalThis.localStorage?.getItem?.(jarColorKey)??'[]')
    return Array.from({length:count},(_,i)=>Number.isInteger(parsed?.[i])?parsed[i]:0xd8c7a3)
  }catch{return Array.from({length:count},()=>0xd8c7a3)}
}
function writeJarCount(count,colors=[]){
  try{
    globalThis.localStorage?.setItem?.(jarKey,String(count))
    globalThis.localStorage?.setItem?.(jarColorKey,JSON.stringify(colors))
  }catch{}
}

export function createStory({scene,camera,cotton=null,linen=null,pits=null,pivot=null,visit=defaultVisit,fit,onTomorrow}={}){
  const {visitor,payment,waiting}=visit
  const paysButtons=payment.kind==='buttons'
  const knockCount={'one-knock':1,'two-knocks':2,'three-knocks':3}[visitor.knock]??2
  const material=clothMaterial(cotton??linen)
  const parcel=visit.wrapping==='parcel'
  const ferry=visit.wrapping==='ferry'
  if(ferry)material.color.set(0x86bfe0)
  if(parcel)material.color.set(0xc39650)
  const scarf=makeScarf(material,parcel?0xe3c88a:ferry?0xa9d4ea:0xa3302f)
  const group=new T.Group()
  group.add(scarf.bundle,scarf.flat,scarf.folded)
  scene?.add?.(group)
  const line=storyLine()
  const choice=paysButtons?storyElement('story-choice'):null
  if(choice){
    choice.textContent='Mend another piece'
    choice.setAttribute?.('href','shelf.html')
    choice.style.display='none'
    // The page for the phone has no shelf page, its pieces are in the menu.
    choice.onclick=e=>{
      const picker=globalThis.__KINTSUGI_MEND_PAGE__&&globalThis.document.querySelector('#piece-picker')
      if(!picker)return
      e.preventDefault()
      picker.open=true
    }
  }
  const start=new V(0,.004,.245),stop=new V(0,.004,.045),edge=new V(-.150,.004,.205)
  const scarfOut=edge.clone().add(new V(0,0,.34))
  const pivotStart=pivot?pivot.position.clone():new V()
  const pivotOut=pivotStart.clone().add(new V(0,0,.43))
  const jarPosition=new V(.118,.005,-.183)
  const jar=paysButtons?makeJar():null
  if(jar){
    jar.position.copy(jarPosition)
    jar.visible=false
    scene?.add?.(jar)
  }
  let tomorrow=null,settlement=null
  if(waiting){
    const wrap=material.clone()
    wrap.color.set(0xc39650)
    tomorrow=makeBundle(wrap,0xe3c88a).bundle
    tomorrow.name=waiting.jobId
    tomorrow.scale.setScalar(.93)
    tomorrow.rotation.y=.27
    tomorrow.visible=false
    scene?.add?.(tomorrow)
  }
  group.position.copy(start)
  const pieces=[]
  const buttons=[]
  const jarTokens=[]
  const buttonGeometryShared=paysButtons?buttonGeometry():null
  const buttonColors=payment.colors
  const buttonTargets=[new V(-.047,.006,.086),new V(-.015,.006,.105),new V(.020,.006,.078),new V(.052,.006,.103)]
  const stillQ=new Q(),rollQ=new Q().setFromEuler(new T.Euler(0,0,Math.PI/2))
  const buttonRollDuration=.34,buttonRollGap=.36
  let sim=null,phase='enter',phaseAt=0,time=0,openAt=null,knocks=0,resumed=false,answerMs=null
  let advancing=false
  if(visit.returned){
    phase=tomorrow?'waiting':'returned'
    phaseAt=-.65
    group.visible=false
    if(pivot)pivot.visible=false
  }
  let jarred=paysButtons?readJarCount():0,buttonClicks=0,jarColors=paysButtons?readJarColors(jarred):[]
  const projected=new V(),scratch=new V(),scratchQ=new Q()
  function screenOf(world){
    projected.copy(world).project(camera)
    return {x:(projected.x+1)*innerWidth/2,y:(1-projected.y)*innerHeight/2}
  }
  function addJarToken(color=0xd8c7a3,count=jarred){
    const token=new T.Mesh(buttonGeometryShared,buttonMaterial(color,pits))
    token.scale.setScalar(.72)
    token.position.set(((count%2)-.5)*.009,.004+Math.floor(count/2)*.003,((count%3)-1)*.004)
    token.rotation.y=count*.8
    token.castShadow=token.receiveShadow=true
    jar.add(token)
    jarTokens.push(token)
  }
  for(let i=0;i<jarred;i++)addJarToken(jarColors[i],i)
  if(jarred)jar.visible=true
  function makeButtons(){
    for(const [index,color] of buttonColors.entries()){
      const mesh=new T.Mesh(buttonGeometryShared,buttonMaterial(color,pits))
      mesh.castShadow=mesh.receiveShadow=true
      const target=buttonTargets[index]
      mesh.position.copy(target).add(new V(0,.010,.17))
      mesh.quaternion.copy(rollQ)
      mesh.visible=false
      scene?.add?.(mesh)
      buttons.push({mesh,color,index,target,start:mesh.position.clone(),delay:index*buttonRollGap,state:'waiting',dropAt:null,dropFrom:null,clickStarted:false,clickLanded:false})
    }
  }
  function activeLine(){
    if(phase==='enter'||phase==='ready')return {line:visit.line,small:visit.small??visitor.name}
    if(phase==='goodbye'||phase==='leaving')return {line:settlement?.farewell??visitor.exit}
    if(phase==='waiting'||phase==='returned')return {line:visit.day.next,small:visit.day.aside}
    if((phase==='buttons'||phase==='jar')&&buttons.every(b=>b.state==='still'||b.state==='dropping'||b.state==='jarred'))return payment
    return null
  }
  function placeLine(){
    if(!line)return
    const step=activeLine()
    line.node.style.display=step?'':'none'
    if(!step)return
    line.main.textContent=step.line
    line.small.textContent=step.small??''
    line.node.style.left=innerWidth/2+'px'
    const portrait=innerHeight>=innerWidth
    line.node.style.top=Math.max(54,innerHeight*(portrait?.16:.11))+'px'
  }
  function open(){
    if(openAt!=null)return
    openAt=time
    phase='opening'
    phaseAt=time
    answerMs=0
    click()
  }
  // A visit that was put down halfway: no knock and no scarf, everything where it was left.
  function resume(){
    resumed=true
    openAt=time-9
    phase='opening'
    group.rotation.set(0,0,0)
    for(const p of pieces)p.mesh.visible=true
    updateOpening()
  }
  function scatterPosition(p,t,out){
    const from=p.storyFrom,home=p.home
    const u=easeOut(clamp(t,0,1))
    out.lerpVectors(from,home,u)
    out.y=.012+Math.sin(Math.PI*u)*.045+(1-u)*.015
    return out
  }
  function updateOpening(){
    if(openAt==null)return
    const open=time-openAt
    const knotU=smooth(open/.28)
    scarf.knot.position.x=-.018*knotU
    scarf.knot.rotation.z=.8*knotU
    scarf.leftEnd.position.x=-.018-.022*knotU
    scarf.rightEnd.position.x=.018+.022*knotU
    const flatU=smooth((open-.12)/.34)
    scarf.bundle.scale.set(1.3*(1+.18*flatU),1.3*Math.max(.16,1-.84*flatU),1.3*(1+.24*flatU))
    scarf.bundle.rotation.x=.30*flatU
    if(flatU>.18)scarf.flat.visible=true
    const clothScale=.72+.28*smooth((open-.16)/.24)
    scarf.flat.scale.set(clothScale,1,clothScale)
    if(flatU>=1)scarf.bundle.visible=false
    for(const [index,p] of pieces.entries()){
      const local=(open-.18-index*.032)/.38
      if(local<=0)continue
      if(p.state==='bundled'){
        p.state='arriving'
        p.mesh.visible=true
      }
      if(p.state!=='arriving')continue
      scatterPosition(p,local,p.mesh.position)
      p.mesh.quaternion.slerpQuaternions(p.storyQ,p.rest,smooth(local))
      if(local>=1){
        sim?.drop(p,.001)
        p.mesh.visible=true
      }
    }
    if(pieces.length&&pieces.every(p=>p.state!=='bundled'&&p.state!=='arriving')){
      const fold=smooth((open-1.0)/.42)
      group.position.lerpVectors(stop,edge,fold)
      group.rotation.y=-.22*fold
      if(fold>.95)scarf.folded.visible=true
      if(fold>=1){scarf.flat.visible=false;scarf.folded.visible=true}
      if(fold>=1&&phase==='opening'){
        phase='play'
        phaseAt=time
      }
    }
  }
  function updateButtons(){
    if(phase!=='buttons'&&phase!=='jar')return
    const elapsed=time-phaseAt
    let settled=0
    for(const button of buttons){
      const local=(elapsed-button.delay)/buttonRollDuration
      if(button.state==='waiting'){
        if(local<0)continue
        if(!button.clickStarted){click();button.clickStarted=true;buttonClicks++}
        button.state='rolling'
        button.mesh.visible=true
      }
      if(button.state==='rolling'){
        const u=clamp(local,0,1)
        button.mesh.position.lerpVectors(button.start,button.target,easeOut(u))
        button.mesh.position.y=.006+Math.sin(Math.PI*u)*.006
        const fall=smooth((u-.68)/.32)
        scratchQ.slerpQuaternions(rollQ,stillQ,fall)
        button.mesh.quaternion.copy(scratchQ)
        button.mesh.rotateX(-u*7.5)
        if(u>=1){
          button.mesh.position.copy(button.target)
          button.mesh.quaternion.identity()
          button.state='still'
          if(!button.clickLanded){click();button.clickLanded=true;buttonClicks++}
        }
      }
      if(button.state==='still')settled++
      if(button.state==='dropping'){
        const u=clamp((time-button.dropAt)/.45,0,1)
        const end=scratch.copy(jarPosition).add(new V(0,.035,0))
        button.mesh.position.lerpVectors(button.dropFrom,end,easeOut(u))
        button.mesh.position.y+=Math.sin(Math.PI*u)*.035
        button.mesh.scale.setScalar(1-.28*u)
        button.mesh.rotateX(.08)
        if(u>=1){
          button.state='jarred'
          button.mesh.visible=false
          addJarToken(button.color,jarred-1)
          click()
        }
      }
    }
    if(settled===buttons.length&&phase==='buttons')phase='jar'
    if(buttons.length&&buttons.every(b=>b.state==='jarred')&&phase!=='choice'){
      phase='choice'
      phaseAt=time
      if(choice)choice.style.display=''
    }
  }
  function tick(dt){
    time+=dt
    if(!visit.returned&&!resumed&&knocks<knockCount&&time>=.12+knocks*.34){
      knock()
      knocks++
    }
    if(phase==='enter'){
      const u=smooth(time/.55)
      group.position.lerpVectors(start,stop,u)
      group.rotation.z=.10*Math.sin(time*17)*(1-u)
      if(u>=1){phase='ready';phaseAt=time;group.position.copy(stop)}
    }else if(phase==='ready'){
      group.position.copy(stop)
      group.rotation.z=.035*Math.sin(time*5.2)
      group.rotation.x=.018*Math.sin(time*4.1+1)
    }
    if(phase==='opening'||phase==='play')updateOpening()
    if(phase==='goodbye'&&time-phaseAt>goodbyeSeconds){
      phase='leaving'
      phaseAt=time
    }
    if(phase==='leaving'){
      const u=smooth((time-phaseAt)/1.1)
      if(pivot)pivot.position.lerpVectors(pivotStart,pivotOut,u)
      group.position.lerpVectors(edge,scarfOut,u)
      group.rotation.y=-.22-.38*u
      if(u>=1){
        phaseAt=time
        if(pivot)pivot.visible=false
        if(paysButtons){
          phase='buttons'
          jar.visible=true
          makeButtons()
        }else{
          phase=tomorrow?'waiting':'returned'
          group.visible=false
        }
      }
    }
    if(phase==='waiting'){
      tomorrow.visible=true
      const age=time-phaseAt
      tomorrow.position.set(0,.008,.245-.225*smooth(age/.65))
      // Let the parcel sit quietly before the knot gives a little nod.
      const beat=(age-.65)%6-3
      if(visit.nextDayId&&beat>0&&beat<1){
        tomorrow.rotation.z=.085*Math.sin(2*Math.PI*beat)*Math.sin(Math.PI*beat)
        // Rock on the lower cloth edge, 78 mm from the centre.
        tomorrow.position.y+=.078*Math.abs(Math.sin(tomorrow.rotation.z))
      }else tomorrow.rotation.z=0
    }
    updateButtons()
    placeLine()
  }
  function bindPieces(list,physics){
    pieces.push(...list)
    sim=physics
    for(const [index,p] of pieces.entries()){
      p.state='bundled'
      p.body?.setEnabled?.(false)
      p.mesh.visible=false
      p.shadow.visible=false
      p.foot.visible=false
      if(p.outline)p.outline.visible=false
      p.storyFrom=stop.clone().add(new V((index%3-1)*.012,.004,index/8*.01-.004))
      p.storyQ=new Q().setFromEuler(new T.Euler(.32*Math.sin(index*1.7),index*.41,.28*Math.cos(index*1.3))).multiply(p.rest)
      p.mesh.position.copy(p.storyFrom)
      p.mesh.quaternion.copy(p.rest)
    }
  }
  function tap(e){
    if(phase==='enter'||phase==='ready'){
      const at=screenOf(group.position)
      if(Math.hypot(e.clientX-at.x,e.clientY-at.y)>95)return false
      open()
      return true
    }
    if(phase==='waiting'&&visit.nextDayId&&tomorrow.visible){
      const at=screenOf(tomorrow.position)
      if(Math.hypot(e.clientX-at.x,e.clientY-at.y)>95)return false
      if(!advancing&&startTomorrow(visit)){
        advancing=true
        onTomorrow?.()
      }
      return true
    }
    if(phase==='jar'){
      const reach=b=>{const at=screenOf(b.mesh.position);return Math.hypot(e.clientX-at.x,e.clientY-at.y)}
      const near=buttons.filter(b=>b.state==='still').sort((a,b)=>reach(a)-reach(b))
      for(const button of near.slice(0,1)){
        if(reach(button)<=34){
          button.state='dropping'
          button.dropAt=time
          button.dropFrom=button.mesh.position.clone()
          jarred++
          jarColors=jarColors.slice(0,jarred-1)
          jarColors.push(button.color)
          writeJarCount(jarred,jarColors)
          click()
          return true
        }
      }
    }
    return false
  }
  function goodbye(grades){
    if(phase!=='play')return
    if(visit.jobId)settlement=settleVisit({...visit,fit},grades)
    phase='goodbye'
    phaseAt=time
  }
  tick.pieces=pieces
  tick.tap=tap
  tick.bindPieces=bindPieces
  tick.open=open
  tick.goodbye=goodbye
  tick.state=()=>({
    phase,time,openAt,answerMs,knocks,day:visit.day?.id,visitor:visitor.id,piece:visit.piece,jobId:visit.jobId,
    waiting:tomorrow?.visible?{jobId:tomorrow.name,piece:waiting.piece.model}:null,
    saved:settlement?.ok,duplicate:settlement?.duplicate,
    bundle:group.position.toArray(),flatVisible:scarf.flat.visible,
    bundleVisible:scarf.bundle.visible,scarf:scarf.flat.scale.toArray(),foldedVisible:scarf.folded.visible,flatLowest:Math.min(...Array.from({length:scarf.flat.children[0].geometry.attributes.position.count},(_,i)=>scarf.flat.children[0].geometry.attributes.position.getY(i)))+group.position.y,jarred,jarVisible:jar?.visible??false,
    choiceVisible:choice?choice.style.display!=='none':false,buttonClicks,jarColors:jarColors.slice(),line:line?.main.textContent??null,smallLine:line?.small.textContent??null,lineVisible:line?line.node.style.display!=='none':false,
    pivot:pivot?pivot.position.toArray():null,
    buttons:buttons.map(b=>({index:b.index,color:b.color,state:b.state,visible:b.mesh.visible,position:b.mesh.position.toArray()})),
    pieces:pieces.map(p=>({id:p.id,state:p.state,visible:p.mesh.visible,position:p.mesh.position.toArray()}))
  })
  tick.resume=resume
  tick.holdsPieces=()=>phase==='enter'||phase==='ready'||phase==='opening'
  tick.group=group
  tick.bundlePoint=()=>screenOf(tomorrow?.visible?tomorrow.position:group.position)
  tick.buttonPoints=()=>buttons.map(b=>({state:b.state,...screenOf(b.mesh.position)}))
  // 0 while the dish is on the mat, 1 once it has left with the scarf.
  tick.gone=()=>phase==='leaving'?smooth((time-phaseAt)/1.1):['buttons','jar','choice','waiting','returned'].includes(phase)?1:0
  tick.turnSpeed=()=>phase==='goodbye'?Math.PI*2/goodbyeSeconds*(1-Math.cos(Math.PI*2*Math.min(1,(time-phaseAt)/goodbyeSeconds))):0
  tick.jar=jar
  return tick
}
