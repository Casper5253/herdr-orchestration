import {sprig} from './plum.js'
import {contact,windowLight} from './light.js'
import * as T from 'three'
import {FBXLoader} from 'three/addons/loaders/FBXLoader.js'
import {inspect} from './inspect.js'
import {assetPath} from './asset-path.js'
import {loadPackedFbx} from './fbx-json.js'
import {createRenderScale} from './render-scale.js'
import {findPiece,buildPiece,paintMap} from './pieces.js'
import {visitFromHash} from './visits.js'
import {resumeVisit} from './visit-day.js'

const mending=document.body.hasAttribute('data-mend')
const workshopPromise=mending?import('./mend.js'):null
const params=new URLSearchParams(location.search)
const strictPage=mending?globalThis.__KINTSUGI_MEND_PAGE__:null
const visit=mending&&resumeVisit(visitFromHash(strictPage?.hash??location.hash))
const storyCapture=visit&&params.get('storyCapture')==='empty'
const storyCaptureApi=visit&&params.has('storyCapture')
const renderScale=mending?createRenderScale({override:params.get('renderScale')}):null
const piece=findPiece(mending?(visit?.route??strictPage?.piece??params.get('piece')):null)??findPiece('bowl')
const startAtGold=!visit&&piece.startGold===true&&params.get('start')==='gold'
const renderer = new T.WebGLRenderer({antialias:true, powerPreference:'high-performance'})
document.body.append(renderer.domElement)
renderer.toneMapping=T.ACESFilmicToneMapping
renderer.toneMappingExposure=1.1
renderer.shadowMap.enabled=true
renderer.shadowMap.type=mending ? T.PCFSoftShadowMap : T.PCFShadowMap
const scene = new T.Scene()
scene.background=new T.Color(0x724936)
const camera=new T.PerspectiveCamera(34,1,.008,2)
const center=new T.Vector3(0,.042,0)
camera.position.set(.05,.275,.232)
if(mending)camera.position.set(.016,.433,.31)
camera.lookAt(center)
function resize(){
  camera.aspect=innerWidth/innerHeight
  camera.fov=2*Math.atan((mending ? .337/Math.min(1,camera.aspect/1.52) : .328/Math.min(1,camera.aspect)))*180/Math.PI
  renderer.setPixelRatio(mending ? renderScale.resize(innerWidth,innerHeight,devicePixelRatio) : Math.min(devicePixelRatio,1.75))
  renderer.setSize(innerWidth,innerHeight)
  camera.updateProjectionMatrix()
}
window.onresize=resize
resize()

// Linear HDR studio with a shoji window and warm bounce from the opposite wall.
const studio=new T.Scene()
function panel(x,y,z,w,h,r,g,b){
  const mesh=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({color:new T.Color(r,g,b)}))
  mesh.position.set(x,y,z)
  mesh.lookAt(0,0,0)
  studio.add(mesh)
}
studio.background=new T.Color(.19,.136,.11)
for(let i=0;i<3;i++)for(let j=0;j<2;j++) panel(-3,1+j*1.18,(i-1)*.87,.81,1.09,7,8,9)
panel(2,1,2,1,3,2,1.4,.95)
panel(0,2,-3,4,.6,6,4,2)
const sun=new T.DirectionalLight(0xffdfaf,4.1)
sun.position.set(-.28,.39,-.17)
sun.castShadow=true
Object.assign(sun.shadow.camera,{left:-.31,right:.31,top:.31,bottom:-.31,near:.05,far:1})
const size=mending ? 512 : 1024
sun.shadow.mapSize.set(size,size)
sun.shadow.radius=6
sun.shadow.normalBias=.00065
scene.add(sun)
scene.environmentIntensity=.79
const loader=new FBXLoader()
const loadFbx=name=>strictPage?.strict?loadPackedFbx(loader,assetPath(name+'.json')):loader.loadAsync(assetPath(name))
const [original,bench]=await Promise.all([
  piece.asset?loadFbx(piece.asset(mending)):null,
  loadFbx('Workbench.fbx')
])
const mat=(color,roughness=.6,metalness=0)=>new T.MeshStandardMaterial({color,roughness,metalness})
const surface={
  Glaze:mat(0x87c6bc,.19),Clay:mat(0x985337,.84),Wood:mat(0x693b22),
  Ceramic:mat(0x57746d,.29),Metal:mat(0x958a82,.32,.8),Cloth:mat(0xb47941),
  Lacquer:mat(0x6b221b,.23)
}
async function texture(name,{linear=false,flipY=false}={}){
  const response=await fetch(assetPath(name+'.jpg'))
  if(!response.ok)throw new Error('texture load failed: '+name)
  const blob=await response.blob()
  const image=flipY?await createImageBitmap(blob,{imageOrientation:'flipY'}):await createImageBitmap(blob)
  const t=new T.Texture(image)
  t.flipY=false
  t.needsUpdate=true
  t.colorSpace=linear?T.NoColorSpace:T.SRGBColorSpace
  t.wrapS=t.wrapT=T.RepeatWrapping
  t.anisotropy=4
  return t
}
const texturePromise=Promise.all([
  texture('porcelain'),texture('stoneware'),texture('pits',{linear:true}),
  texture('walnut',{flipY:true}),texture('linen',{flipY:true}),texture('cotton',{flipY:true})
])
const pmrem=new T.PMREMGenerator(renderer)
scene.environment=pmrem.fromScene(studio,.015,.1,10).texture
pmrem.dispose()
const [porcelain,clay,pits,walnut,linen,cotton]=await texturePromise
porcelain.flipY=clay.flipY=pits.flipY=false
Object.assign(surface.Glaze,{map:porcelain,color:new T.Color(0xffffff),roughness:.235,bumpMap:pits,bumpScale:.00038})
Object.assign(surface.Clay,{map:clay,color:new T.Color(0xffffff),bumpMap:pits,bumpScale:.001})
function planar(m,map,width,height){
  const {uv,position}=m.geometry.attributes
  m.updateWorldMatrix(true,false)
  const p=new T.Vector3()
  for(let i=0;i<uv.count;i++){
    p.fromBufferAttribute(position,i).applyMatrix4(m.matrixWorld)
    uv.setXY(i,p.x/width+.5,p.z/height+.5)
  }
  m.material=mat(0xffffff,map === walnut ? .52 : .92)
  m.material.map=map
}
for(const model of [bench,original]) model?.traverse(m=>{
  if(!m.isMesh)return
  const replace=x=>surface[x.name]??surface.Wood
  m.material=Array.isArray(m.material)?m.material.map(replace):replace(m.material)
  m.receiveShadow=true
  m.castShadow=m.name!=='Workbench'
  if(m.name.startsWith('Gold')||m.name==='JarLid')m.visible=false
  if(m.name==='BrushRest'){m.position.x-=.198;m.position.z-=.015}
  if(m.name.startsWith('Brush_Fine')){
    const fine=m.name.endsWith('1')
    m.position.x=fine ? .133 : .154
    m.position.y=.0185
    m.position.z=fine?-.024:-.019
    m.rotation.y=fine?-.16:-.09
    m.rotation.x=.084
    if(fine)m.material[0]=mat(0x882c23,.34)
    m.material[2]=mat(fine?0x392321:0xb68652,.85)
  }
  if(m.name==='LacquerDish')m.position.set(.118,0,-.135)
  
  if(m.name==='Workbench'){
    m.scale.y*=1.7
    m.position.z*=1.7
    planar(m,walnut,.73,.37)
  }
  if(m.name==='FoldedCloth'){
    m.position.set(-.187,0,-.134)
    m.scale.z*=.57
    planar(m,cotton,.18,.15)
  }
  if(m.name==='FeltPad'){
    m.scale.x*=.65
    m.scale.y*=.8
    planar(m,linen,.208,.192)
  }
})
scene.add(bench)
const tools=new T.Group()
tools.position.set(.142,0,-.03)
scene.add(tools)
for(const child of [...bench.children])if(child.name.startsWith('Brush'))tools.attach(child)
tools.rotation.y=-.42
tools.position.set(.146,0,-.035)
bench.getObjectByName('FeltPad').rotation.z+=.09
async function paintedGlaze(piece){
  let tex
  if(strictPage?.strict){
    const name=piece.hash+'-glaze.png'
    const response=await fetch(assetPath(name))
    if(!response.ok)throw new Error('texture load failed: '+name)
    const image=await createImageBitmap(await response.blob(),{imageOrientation:'flipY'})
    tex=new T.Texture(image)
    tex.flipY=false
    tex.needsUpdate=true
  }else{
    const {pixels,width,height}=paintMap(piece)
    const c=document.createElement('canvas');c.width=width;c.height=height
    const x=c.getContext('2d'),img=x.createImageData(width,height)
    img.data.set(pixels)
    x.putImageData(img,0,0)
    tex=new T.CanvasTexture(c)
  }
  tex.colorSpace=T.SRGBColorSpace
  tex.wrapT=T.ClampToEdgeWrapping;tex.wrapS=piece.paint.wrap?T.RepeatWrapping:T.ClampToEdgeWrapping;tex.anisotropy=4
  if(piece.paint.bounds){
    const {uMin,uMax,vMin,vMax}=piece.paint.bounds(piece.row)
    tex.repeat.set(1/(uMax-uMin),1/(vMax-vMin))
    tex.offset.set(-uMin/(uMax-uMin),-vMin/(vMax-vMin))
    tex.updateMatrix()
  }
  return tex
}
if(piece.paint)Object.assign(surface.Glaze,{map:await paintedGlaze(piece),roughness:.24})
const pivot=new T.Group()
const dish=await buildPiece(piece,surface,original)
const {bowl}=dish
if(visit)bowl.traverse(part=>{if(part.isMesh)part.visible=false})
pivot.add(bowl)
scene.add(pivot)
pivot.updateMatrixWorld()
const support=[]
if(!mending)bowl.traverse(points=>{
  if(!points.isMesh)return
  const positions=points.geometry.attributes.position
  for(let i=0;i<positions.count;i+=6)
    support.push(new T.Vector3().fromBufferAttribute(positions,i).applyMatrix4(points.matrixWorld))
})
const up=new T.Vector3(), inv=new T.Quaternion()
function base(q){
  up.set(0,-1,0).applyQuaternion(inv.copy(q).invert())
  if(mending)return mendStep?.base(q)??center.y
  let depth=0
  for(const p of support)depth=Math.max(depth,p.dot(up))
  return depth+.005
}
const flowers=sprig()
if(piece.flowers!==false)scene.add(flowers)
if(mending){
  flowers.position.x=-.112
  bench.getObjectByName('ShardTray').visible=false
  Object.assign(sun.shadow.camera,{left:-.49,right:.49,bottom:-.49,top:.49})
  sun.shadow.camera.updateProjectionMatrix()
  tools.position.x+=.114
  bench.getObjectByName('FeltPad').scale.set(1.27,1.34,1)
  bench.getObjectByName('FeltPad').rotation.z=0
  bench.getObjectByName('LacquerDish').position.set(.207,0,-.185)
  bench.getObjectByName('FoldedCloth').position.x=-.295
}
const turnPlateButton=mending?document.querySelector('#turn-plate'):null
if(visit&&turnPlateButton)turnPlateButton.hidden=true
const workshop=mending ? await workshopPromise : null
const story=visit&&!storyCapture?(await import('./story.js')).createStory({
  scene,camera,cotton,pits,pivot,visit,fit:dish.fit,onTomorrow:()=>location.reload()
}):null
// A returned job has no live shards, fit prompts or finish controls.
const waiting=story&&visit.returned
if(waiting)renderer.domElement.addEventListener('pointerdown',story.tap)
const mendStep=mending&&!waiting ? await workshop.mend({scene,bowl,camera,canvas:renderer.domElement,pivot,autoJoin:startAtGold,fit:dish.fit,story}) : null
// Layers, because the mending loop sets visible again on every frame.
if(storyCapture)scene.traverse(part=>{if(/^(Target|Shade|Foot)_/.test(part.name))part.layers.disableAll()})
if(storyCaptureApi&&story)Object.assign(window,{storyCaptureBundlePoint:()=>story.bundlePoint(),storyCaptureState:()=>story.state(),storyCaptureButtons:()=>story.buttonPoints()})
windowLight(scene,await texture('screen',{linear:true,flipY:true}))
if(!mending){
contact(scene,.118,.0005,-.135,.104,.104,.9)
const toolShade=contact(scene,.15,.0005,-.035,.14,.05,.8)
toolShade.rotation.order='YXZ'
toolShade.rotation.y=-.17
contact(scene,-.167,.0005,.011,.15,.15,.55)
contact(scene,-.187,.0005,-.134,.25,.19,.67)
}
const shade=contact(scene,0,.0051,0,.173,.16,.72)
const prepared=mendStep ? await workshop.prepare({pivot,camera,scene,renderer,seams:dish.seams}) : null
const update=inspect(renderer.domElement,pivot,camera,base,center,()=>waiting||mendStep?.dragging?.(),()=>!mendStep||finishing||mendStep.turnPlate())
let craft,finishing=false,mendZoom=1
if(mending)window.renderScaleStatus=()=>({...renderScale.status(),stroke:craft?.strokeActive?.()??false})
const lastShadow=new T.Quaternion()
let shadowHeight=0
let last=performance.now()
function frame(now){
  const frameMs=now-last
  const dt=Math.max(0,Math.min(.05,frameMs/1000))
  if(waiting){
    update.setZoom(camera.aspect<1?1.7:1.15)
    story(dt)
  }
  const lift=update(dt)
  const joined=mendStep?.(dt)??0
  const gone=story?.gone()??0
  if(visit&&turnPlateButton)turnPlateButton.hidden=waiting||(story?.holdsPieces?.()??false)||joined===mendStep?.total||finishing
  if(mendStep&&!finishing){
    const wanted=mendStep.closeUp()?(camera.aspect<1?2:1.3):1
    if(wanted!==mendZoom)update.setZoom(mendZoom=wanted)
  }
  if(mendStep&&joined===mendStep.total&&!finishing){
    finishing=true
    workshop.finish({...prepared,fits:mendStep.fits,pivot,camera,canvas:renderer.domElement,scene,inspect:update,startAtGold,onLastGold:grades=>{story?.goodbye(grades);return !!story}}).then(step=>craft=step)
  }
  if(craft){
    renderer.shadowMap.autoUpdate=false
    if(lastShadow.angleTo(pivot.quaternion)>.002||Math.abs(shadowHeight-pivot.position.y)>.0001){
      renderer.shadowMap.needsUpdate=true
      lastShadow.copy(pivot.quaternion)
      shadowHeight=pivot.position.y
    }
    craft(dt)
    const turnSpeed=story?.turnSpeed()??0
    if(turnSpeed)update.spin(turnSpeed*dt)
    if(gone){
      // Close enough to pick up a button, wide enough to keep the jar in view.
      update.setZoom(camera.aspect<1?1.7:1.15)
      renderer.shadowMap.needsUpdate=true
      const score=document.querySelector('#scores')
      if(score)score.style.opacity=1-gone
    }
  }
  last=now
  if(renderScale){
    const ratio=renderScale.frame(frameMs,craft?.strokeActive?.()??false)
    if(ratio!==renderer.getPixelRatio())renderer.setPixelRatio(ratio)
  }
  shade.material.opacity=(.75-.49*lift)*(mending ? Math.min(1,joined*.4) : 1)*(1-gone)
  renderer.render(scene,camera)
  requestAnimationFrame(frame)
}
frame(last)
if(mending)requestAnimationFrame(()=>document.querySelector('#arrival')?.classList.add('ready'))
renderer.domElement.dataset.ready='yes'
export function pose(){
  return {zoom:camera.zoom,y:pivot.position.y,q:pivot.quaternion.toArray(),draws:renderer.info.render.calls}
}
performance.mark('live')
