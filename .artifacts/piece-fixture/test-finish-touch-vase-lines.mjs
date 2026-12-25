import assert from 'node:assert/strict'
import * as T from 'three'

const noop=()=>{}
const node=()=>({style:{},dataset:{},append:noop,remove:noop,setAttribute:noop,querySelectorAll:()=>[],classList:{add:noop,remove:noop,toggle:noop},
  getContext:()=>({createRadialGradient:()=>({addColorStop:noop}),fillRect:noop}),replaceChildren:noop})
const fields=Array.from({length:5},node)
const panel={querySelectorAll:()=>fields}
const elements=new Map()
const querySelector=s=>{
  if(s==='aside')return panel
  if(!elements.has(s))elements.set(s,node())
  return elements.get(s)
}
const events={}
const addEventListener=(name,fn)=>(events[name]??=[]).push(fn)
const canvas={addEventListener,setPointerCapture:noop}
const [W,H]=(process.env.SIZE??'390x844').split('x').map(Number)
let now=0
Object.assign(globalThis,{
  innerWidth:W,innerHeight:H,window:{addEventListener,URL,performance},addEventListener,
  document:{createElement:node,querySelector},requestAnimationFrame:noop,setTimeout:noop
})
Object.defineProperty(performance,'now',{value:()=>now})
const {finish}=await import('./finish.js')
const {metal}=await import('./metal.js')
const {tallVase}=await import('./vase.js')
const {inspect}=await import('./inspect.js')
const {clearOfFinger}=await import('./touch-twist.js')

const scene=new T.Scene(),pivot=new T.Group()
const center=new T.Vector3(0,.042,0)
const aspect=W/H,camera=new T.PerspectiveCamera(2*Math.atan(.337/Math.min(1,aspect/1.52))*180/Math.PI,aspect,.008,2)
camera.position.set(.016,.433,.31)
camera.lookAt(center)
camera.updateMatrixWorld()
const {bowl,seams}=tallVase({row:process.env.PIECE_ROW??'vase',Glaze:new T.MeshBasicMaterial(),Clay:new T.MeshBasicMaterial()})
scene.add(pivot)
for(const mesh of [...bowl.children])pivot.add(mesh)
const zones=await metal(pivot,seams)
const update=inspect(canvas,pivot,camera,()=>0,center)
const craft=await finish({pivot,camera,canvas,inspect:update,zones,fits:Array(9).fill(0),tools:{show:noop,hide:noop,hideGhost:noop,ghost:noop}})
function advance(ms){
  for(const end=now+ms;end-now>1e-8;){
    const dt=Math.min((end-now)/1000,1/60)
    now+=dt*1000
    update(dt)
    camera.updateMatrixWorld()
    craft(dt)
    scene.updateMatrixWorld()
  }
}
function send(type,point){
  let stopped=false
  const event={type,pointerType:'touch',button:0,buttons:type==='pointerup'?0:1,isPrimary:true,pointerId:1,clientX:point.x,clientY:point.y,
    timeStamp:now,stopImmediatePropagation(){stopped=true},preventDefault:noop}
  for(const handle of events[type]??[]){
    if(stopped)break
    handle(event)
  }
  if(!stopped)canvas['on'+type]?.(event)
}
const down=p=>send('pointerdown',p),move=p=>send('pointermove',p),up=p=>send('pointerup',p)
function stroke(points){
  down(points[0].xy)
  for(const cell of points.slice(1))move(cell.xy)
  up(points.at(-1).xy)
}
advance(2400)
const tipOffset=clearOfFinger(96)
function fingerFor(cell,index,route){
  const prior=route[Math.max(0,index-1)].xy,next=route[Math.min(route.length-1,index+1)].xy
  const tangent=next.clone().sub(prior)
  if(tangent.lengthSq())tangent.normalize()
  const side=new T.Vector2(-tangent.y,tangent.x)
  const brush=cell.xy.clone().addScaledVector(side,Math.sin(index*1.73)*5)
  return brush.sub(new T.Vector2(tipOffset.x,tipOffset.y))
}
function touchStroke(route){
  down(fingerFor(route[0],0,route))
  for(const [index,cell] of route.entries().drop(1)){
    const point=fingerFor(cell,index,route)
    assert.ok(point.x>=0&&point.x<=W&&point.y>=0&&point.y<=H,'the scripted finger leaves the screen')
    move(point)
    advance(9)
  }
  up(fingerFor(route.at(-1),route.length-1,route))
}
for(const [zoneIndex,z] of zones.entries()){
  assert.equal(z.routes.length,1,'vase touch zone '+zoneIndex+' offers one continuous stroke')
  const route=z.routes[0].route
  touchStroke(zoneIndex%2?route:route.slice().reverse())
  assert.ok(route.every(c=>c.wet!=null),'shaky finger did not paint the continuous main line in zone '+zoneIndex)
  const longest=Math.max(0,...z.paintLines.flatMap(line=>line.branches.map(branch=>branch.length)))
  advance(Math.ceil(longest/.048*1000)+900)
  assert.ok(z.cells.every(c=>c.wet!=null),'touch zone '+zoneIndex+' has unpainted main or branch cells')
  advance(2400)
}
console.log(`PASS ${W}x${H}: shaky one-finger strokes paint ${process.env.PIECE_ROW??'vase'} joined cracks continuously and branches fill`)
