import * as T from 'three'
import {FBXLoader} from 'three/addons/loaders/FBXLoader.js'
import {PIECE_ROWS,profileAt} from './vase.js'
import {metal} from './metal.js'
import {windowLight,contact} from './light.js'
import {GlazeWebPool} from './glaze-web-pool.mjs'
import {SHELF_SIZE,shelfGlazeRGBA} from './shelf-glaze.mjs'
import {fracturedPiece,makeBrokenPoses} from './shelf-fracture.mjs'
import {fitCamera,SHELF_FOV,SHELF_DIR,PAD_SCALE} from './shelf-frame.mjs'

const SHELF=['02','06','08','12','14','17','20','24','25','26','31','34']
const mat=(color,roughness=.6,metalness=0)=>new T.MeshStandardMaterial({color,roughness,metalness})

async function loadTexture(loader,name,linear=false){
  const t=await loader.loadAsync('/'+name+'.jpg')
  t.colorSpace=linear?T.NoColorSpace:T.SRGBColorSpace
  t.wrapS=t.wrapT=T.RepeatWrapping
  t.anisotropy=4
  return t
}

async function loadTextures(){
  const loader=new T.TextureLoader()
  const [porcelain,clay,pits,walnut,linen,cotton,screen]=await Promise.all([
    loadTexture(loader,'porcelain'),loadTexture(loader,'stoneware'),loadTexture(loader,'pits',true),
    loadTexture(loader,'walnut'),loadTexture(loader,'linen'),loadTexture(loader,'cotton'),
    loadTexture(loader,'screen',true)
  ])
  porcelain.flipY=clay.flipY=pits.flipY=false
  return {porcelain,clay,pits,walnut,linen,cotton,screen}
}

function patternTexture(row,rgba){
  const size=SHELF_SIZE,c=document.createElement('canvas')
  c.width=c.height=size
  const x=c.getContext('2d'),img=x.createImageData(size,size)
  if(rgba.length!==img.data.length) throw new Error('glaze buffer size mismatch')
  img.data.set(rgba)
  x.putImageData(img,0,0)
  const rMax=Math.max(...row.stops.map(s=>s[1]))*(1+(row.rimWave?.ampR??0))
  const xr=rMax*row.ovalX,zr=rMax*row.ovalZ
  const xMin=-xr*1.02,xMax=xr*1.02,zMin=-zr*1.02,zMax=zr*1.02
  const uMin=.9+xMin*2.35,uMax=.9+xMax*2.35,vMin=.35+zMin*2.32,vMax=.35+zMax*2.32
  const tex=new T.CanvasTexture(c)
  tex.colorSpace=T.SRGBColorSpace
  tex.wrapS=tex.wrapT=T.ClampToEdgeWrapping
  tex.anisotropy=4
  tex.repeat.set(1/(uMax-uMin),1/(vMax-vMin))
  tex.offset.set(-uMin/(uMax-uMin),-vMin/(vMax-vMin))
  tex.updateMatrix()
  return tex
}

function setupStudio(scene,renderer){
  scene.background=new T.Color(0x724936)
  const studio=new T.Scene()
  studio.background=new T.Color(.19,.136,.11)
  const panel=(x,y,z,w,h,r,g,b)=>{
    const mesh=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({color:new T.Color(r,g,b)}))
    mesh.position.set(x,y,z)
    mesh.lookAt(0,0,0)
    studio.add(mesh)
  }
  for(let i=0;i<3;i++)for(let j=0;j<2;j++) panel(-3,1+j*1.18,(i-1)*.87,.81,1.09,7,8,9)
  panel(2,1,2,1,3,2,1.4,.95)
  panel(0,2,-3,4,.6,6,4,2)
  const pmrem=new T.PMREMGenerator(renderer)
  scene.environment=pmrem.fromScene(studio,.015,.1,10).texture
  pmrem.dispose()
  const sun=new T.DirectionalLight(0xffdfaf,4.1)
  sun.position.set(-.28,.39,-.17)
  sun.castShadow=true
  Object.assign(sun.shadow.camera,{left:-.31,right:.31,top:.31,bottom:-.31,near:.05,far:1})
  sun.shadow.mapSize.set(1024,1024)
  sun.shadow.radius=6
  sun.shadow.normalBias=.00065
  scene.add(sun)
  scene.environmentIntensity=.79
}

function configureBench(bench,textures){
  const surface={Wood:mat(0x693b22),Ceramic:mat(0x57746d,.29),Metal:mat(0x958a82,.32,.8),Cloth:mat(0xb47941),Lacquer:mat(0x6b221b,.23)}
  const planar=(m,map,width,height)=>{
    const {uv,position}=m.geometry.attributes
    m.updateWorldMatrix(true,false)
    const p=new T.Vector3()
    for(let i=0;i<uv.count;i++){
      p.fromBufferAttribute(position,i).applyMatrix4(m.matrixWorld)
      uv.setXY(i,p.x/width+.5,p.z/height+.5)
    }
    m.material=mat(0xffffff,map===textures.walnut?.52:.92)
    m.material.map=map
  }
  bench.traverse(m=>{
    if(!m.isMesh)return
    const replace=x=>surface[x.name]??surface.Wood
    m.material=Array.isArray(m.material)?m.material.map(replace):replace(m.material)
    m.receiveShadow=true
    m.castShadow=m.name!=='Workbench'
    if(m.name.startsWith('Brush')||m.name==='BrushRest'||m.name.startsWith('Gold')||m.name==='JarLid'||m.name==='ShardTray'||m.name==='LacquerDish'){
      m.visible=false
      return
    }
    if(m.name==='Workbench'){
      m.scale.y*=1.7
      m.position.z*=1.7
      m.geometry=m.geometry.clone()
      planar(m,textures.walnut,.73,.37)
    }
    if(m.name==='FoldedCloth'){
      m.position.set(-.187,0,-.134)
      m.scale.z*=.57
      m.geometry=m.geometry.clone()
      planar(m,textures.cotton,.18,.15)
    }
    if(m.name==='FeltPad'){
      m.scale.x=PAD_SCALE
      m.scale.y=PAD_SCALE
      m.scale.z=1
      m.position.set(0,m.position.y,0)
      m.geometry=m.geometry.clone()
      planar(m,textures.linen,.32*PAD_SCALE,.24*PAD_SCALE)
    }
  })
  const pad=bench.getObjectByName('FeltPad')
  if(pad) pad.rotation.z+=.09
  return bench
}

function makeSurface(textures,row,glaze){
  const surface={
    Glaze:mat(0x87c6bc,.235),Clay:mat(0x985337,.84),Wood:mat(0x693b22),
    Ceramic:mat(0x57746d,.29),Metal:mat(0x958a82,.32,.8),Cloth:mat(0xb47941),
    Lacquer:mat(0x6b221b,.23)
  }
  Object.assign(surface.Glaze,{map:glaze,color:new T.Color(0xffffff),roughness:.24,bumpMap:textures.pits,bumpScale:.00038})
  Object.assign(surface.Clay,{map:textures.clay,color:new T.Color(0xffffff),bumpMap:textures.pits,bumpScale:.001})
  return surface
}


const ease=p=>p*p*(3-2*p)
const canvas=document.getElementById('studio')
const stage={clientWidth:800,clientHeight:600}

async function mountStudio(id,textures,benchTemplate,glaze){
  const row=PIECE_ROWS[id]
  if(!row)throw new Error('unknown piece '+id)
  const renderer=new T.WebGLRenderer({canvas,antialias:true,powerPreference:'high-performance',preserveDrawingBuffer:true})
  renderer.toneMapping=T.ACESFilmicToneMapping
  renderer.toneMappingExposure=1.1
  renderer.shadowMap.enabled=true
  renderer.shadowMap.type=T.PCFShadowMap
  renderer.setPixelRatio(2)
  renderer.setSize(800,600,false)
  const scene=new T.Scene()
  setupStudio(scene,renderer)
  const camera=new T.PerspectiveCamera(SHELF_FOV,800/600,.005,5)
  const bench=configureBench(benchTemplate.clone(true),textures)
  scene.add(bench)
  bench.updateMatrixWorld(true)
  const pad=bench.getObjectByName('FeltPad')
  const padBox=pad?new T.Box3().setFromObject(pad):null
  const groundY=padBox?padBox.max.y:0
  const surface=makeSurface(textures,row,glaze)
  const dish=fracturedPiece({...surface,row:id})
  const pivot=new T.Group(),bowl=dish.bowl
  pivot.add(bowl);scene.add(pivot);pivot.updateMatrixWorld(true)
  const rawBox=new T.Box3().setFromObject(bowl)
  pivot.position.y=groundY-rawBox.min.y
  pivot.updateMatrixWorld(true)
  const box=new T.Box3().setFromObject(bowl)
  const target=box.getCenter(new T.Vector3());target.x=target.z=0
  const rawW=rawBox.max.x-rawBox.min.x,rawD=rawBox.max.z-rawBox.min.z
  const shards=bowl.children.filter(m=>m.isMesh)
  shards.forEach(m=>m.geometry.computeBoundingSphere())
  const broken=makeBrokenPoses(shards,dish.row.fracture?.seed??0)
  const mendedPts=[],brokenPts=[]
  for(const s of broken){
    const pos=s.mesh.geometry.attributes.position,stride=pos.count>1600?2:1
    for(let i=0;i<pos.count;i+=stride){
      const p=new T.Vector3().fromBufferAttribute(pos,i)
      const h=p.clone().add(s.homePos).add(pivot.position)
      const b=p.clone().applyQuaternion(s.brokenQuat).add(s.brokenPos).add(pivot.position)
      mendedPts.push([h.x,h.y,h.z]);brokenPts.push([b.x,b.y,b.z])
    }
  }
  const footD=2*profileAt(row,row.baseCut)[0]*Math.max(row.ovalX,row.ovalZ)
  contact(scene,0,groundY+.0008,0,Math.max(rawW*1.25,footD*2.4,.05),Math.max(rawD*1.2,footD*2.0,.05),.88)
  windowLight(scene,textures.screen)
  const zones=await metal(pivot,dish.seams)
  for(const z of zones){z.level.value=1;z.lustre.value=1;for(const cell of z.cells)cell.gold=3;z.paint()}
  const fit=fitCamera({mended:mendedPts,broken:brokenPts,target:[target.x,target.y,target.z],dir:SHELF_DIR,fovDeg:SHELF_FOV,aspect:800/600,stageWidth:800})
  camera.aspect=800/600;camera.fov=SHELF_FOV
  camera.position.set(target.x+SHELF_DIR[0]*fit.dist,target.y+SHELF_DIR[1]*fit.dist,target.z+SHELF_DIR[2]*fit.dist)
  camera.near=Math.max(.005,fit.dist-2);camera.far=fit.dist+3
  camera.updateProjectionMatrix();camera.lookAt(target)
  function applyMend(p){
    const k=ease(p)
    for(const s of broken){
      s.mesh.position.lerpVectors(s.brokenPos,s.homePos,k)
      s.mesh.quaternion.slerpQuaternions(s.brokenQuat,s.homeQuat,k)
    }
    const showGold=p>.985
    for(const z of zones)z.mesh.visible=showGold
  }
  // Rendered at twice the size and scaled down: smooth edges, and a whole turn fits in a phone's memory.
  const small=document.createElement('canvas');small.width=800;small.height=600
  const pen=small.getContext('2d',{alpha:false});pen.imageSmoothingQuality='high'
  function shot(yaw,mend){
    pivot.rotation.y=yaw
    applyMend(mend)
    pivot.updateMatrixWorld(true)
    renderer.render(scene,camera)
    pen.drawImage(canvas,0,0,800,600)
    let out=small.toDataURL('image/webp',.86)
    for(const q of [.8,.74,.68,.6,.52,.44,.36,.3,.22,.15]){
      if((out.length-22)*3/4<=70000)break
      out=small.toDataURL('image/webp',q)
    }
    return out
  }
  shot(0,1)
  return {shot,renderer}
}

async function boot(){
  const id=new URLSearchParams(location.search).get('piece')||'02'
  const textures=await loadTextures()
  const bench=await new FBXLoader().loadAsync('/Workbench.fbx')
  const row=PIECE_ROWS[id]
  const rgba=await shelfGlazeRGBA(studioPool,row.pattern,SHELF_SIZE,row.patternSeed??0,(err,pid)=>{throw err},row.palette??'')
  const glaze=patternTexture(row,rgba)
  const mounted=await mountStudio(id,textures,bench,glaze)
  window.studio.shot=mounted.shot
  return {piece:id,width:800,height:600,pixelRatio:2}
}
const studioPool=new GlazeWebPool({threads:Math.min(3,(typeof navigator!=='undefined'&&navigator.hardwareConcurrency)||4),maxCache:3})
addEventListener('pagehide',()=>studioPool.close(),{once:true})
window.studio={shot:null,ready:boot()}
