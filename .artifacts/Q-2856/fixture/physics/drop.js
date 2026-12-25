import R from '@dimforge/rapier3d-compat'
import {Vector3,Quaternion} from 'three'

const rapierReady=Promise.resolve().then(()=>R.init()).then(()=>true,()=>false)

const down=new Vector3(0,-1,0)
const defaultSettleDampDelay=.4,defaultSettleAngularDamping=400,defaultSettleLinearDamping=160,baseAngularDamping=18,baseLinearDamping=8
const axis=new Vector3(), inv=new Quaternion()
export function depth(p,q){
  axis.copy(down).applyQuaternion(inv.copy(q).invert())
  let maximum=-Infinity
  const support=p.mesh?.userData?.hullPositions??p.vertices
  if(p.vertices instanceof Float32Array){
    for(let i=0;i<support.length;i+=3)maximum=Math.max(maximum,axis.x*support[i]+axis.y*support[i+1]+axis.z*support[i+2])
  }else for(const v of support)maximum=Math.max(maximum,axis.dot(v))
  return maximum
}

function meshVertices(mesh){
  const packed=mesh.userData?.physicsPositions??mesh.userData?.hullPositions
  if(packed)return packed
  const vertices=new Map()
  const pos=mesh.geometry.attributes.position
  for(let i=0;i<pos.count;i++){
    const v=new Vector3().fromBufferAttribute(pos,i)
    vertices.set(v.toArray().join(','),v)
  }
  return [...vertices.values()]
}

async function rapierPhysics(pieces,{anchorAngleTolerance=.014,settleDampDelay=defaultSettleDampDelay,settleAngularDamping=defaultSettleAngularDamping,settleLinearDamping=defaultSettleLinearDamping}={}){
  const world=new R.World({x:0,y:-9.81,z:0})
  world.timestep=1/360
  world.integrationParameters.lengthUnit=.05
  world.integrationParameters.numSolverIterations=6
  world.integrationParameters.contact_natural_frequency=68
  world.createCollider(R.ColliderDesc.cuboid(.6,.01,.5).setTranslation(0,-.005,0).setFriction(.85))
  for(const p of pieces){
    p.vertices=meshVertices(p.mesh)
    const hullData=p.vertices instanceof Float32Array?p.vertices:new Float32Array(p.vertices.flatMap(v=>v.toArray()))
    const hull=R.ColliderDesc.convexHull(hullData)
    p.body=world.createRigidBody(R.RigidBodyDesc.dynamic().setAngularDamping(baseAngularDamping).setLinearDamping(baseLinearDamping).setCcdEnabled(true))
    world.createCollider(hull.setFriction(.7).setRestitution(.115).setDensity(2100),p.body)
    drop(p)
  }
  function drop(p,height=.012){
    const b=p.body
    b.setEnabled(true)
    const pos=p.home.clone()
    pos.y=depth(p,p.rest)+.005+height
    b.setTranslation(pos,true)
    b.setRotation(p.rest,true)
    b.setAngularDamping(baseAngularDamping)
    b.setLinearDamping(baseLinearDamping)
    b.setLinvel({x:0,y:0,z:0},true)
    b.setAngvel({x:1.8,y:.2,z:-1},true)
    p.state='loose'
    p.age=0
    p.elapsed=0
    p.settled=null
    p.anchor=null
    p.rock=0
    p.low=null
    p.firstTouch=null
    p.wobble=0
  }
  let accumulator=0
  function step(dt){
    accumulator+=dt
    while(accumulator>=world.timestep){
      if(pieces.some(p=>p.state==='loose'&&p.settled===null))world.step()
      accumulator-=world.timestep
    }
    for(const p of pieces){
      if(p.state!=='loose'||p.settled!==null)continue
      p.elapsed+=dt
      p.mesh.position.copy(p.body.translation())
      p.mesh.quaternion.copy(p.body.rotation())
      p.mesh.position.y=Math.max(p.mesh.position.y,.005+depth(p,p.mesh.quaternion))
      const {position,quaternion}=p.mesh
      const bottom=position.y-depth(p,quaternion)
      if(bottom>.00505)continue
      if(p.firstTouch===null){p.firstTouch=p.elapsed;p.atTouch=quaternion.clone()}
      if(p.elapsed-p.firstTouch>settleDampDelay){
        p.body.setAngularDamping(settleAngularDamping)
        p.body.setLinearDamping(settleLinearDamping)
      }
      p.wobble=Math.max(p.wobble,quaternion.angleTo(p.atTouch))
      p.rock=Math.max(p.rock,quaternion.angleTo(p.rest))
      if(!p.anchor||position.distanceTo(p.anchor.pos)>.00045||quaternion.angleTo(p.anchor.q)>anchorAngleTolerance){
        p.anchor={pos:position.clone(),q:quaternion.clone(),time:p.elapsed}
      }
      if(p.elapsed-p.anchor.time>.14||p.body.isSleeping()){
        p.body.sleep()
        p.settled=p.elapsed
        const low=new Vector3(),v=new Vector3()
        let n=0
        if(p.vertices instanceof Float32Array){
          for(let i=0;i<p.vertices.length;i+=3){
            v.set(p.vertices[i],p.vertices[i+1],p.vertices[i+2]).applyQuaternion(quaternion).add(position)
            if(v.y<.007){low.add(v);n++}
          }
        }else for(const vertex of p.vertices){
          v.copy(vertex).applyQuaternion(quaternion).add(position)
          if(v.y<.007){low.add(v);n++}
        }
        if(n)p.low=low.divideScalar(n)
      }
    }
  }
  return {step,drop,engine:'rapier'}
}

class PlainBody{
  constructor(){
    this.position=new Vector3()
    this.quaternion=new Quaternion()
    this.linvel=new Vector3()
    this.angvel=new Vector3()
    this.enabled=true
    this.sleeping=false
  }
  setEnabled(enabled){this.enabled=enabled;if(enabled)this.sleeping=false}
  setTranslation(position){this.position.copy(position)}
  setRotation(quaternion){this.quaternion.copy(quaternion)}
  setAngularDamping(value){this.angularDamping=value}
  setLinearDamping(value){this.linearDamping=value}
  setLinvel(velocity){this.linvel.copy(velocity)}
  setAngvel(velocity){this.angvel.copy(velocity)}
  translation(){return this.position}
  rotation(){return this.quaternion}
  isSleeping(){return this.sleeping}
  sleep(){this.sleeping=true}
}

function plainPhysics(pieces,{anchorAngleTolerance=.014,settleDampDelay=defaultSettleDampDelay,settleAngularDamping=defaultSettleAngularDamping,settleLinearDamping=defaultSettleLinearDamping}={}){
  const rockX=new Vector3(1,0,0),rockZ=new Vector3(0,0,1),rotation=new Quaternion()
  for(const [index,p] of pieces.entries()){
    p.vertices=meshVertices(p.mesh)
    p.body=new PlainBody()
    p.body.plainIndex=index
    drop(p)
  }
  function drop(p,height=.012){
    const b=p.body
    b.setEnabled(true)
    const pos=p.home.clone()
    pos.y=depth(p,p.rest)+.005+height
    b.setTranslation(pos,true)
    b.setRotation(p.rest,true)
    b.setAngularDamping(baseAngularDamping)
    b.setLinearDamping(baseLinearDamping)
    b.setLinvel({x:0,y:0,z:0},true)
    b.setAngvel({x:1.8,y:.2,z:-1},true)
    p.state='loose'
    p.age=0
    p.elapsed=0
    p.settled=null
    p.anchor=null
    p.rock=0
    p.low=null
    p.firstTouch=null
    p.wobble=0
    p.plainFallVelocity=0
  }
  function step(dt){
    for(const p of pieces){
      if(p.state!=='loose'||p.settled!==null||!p.body.enabled)continue
      p.elapsed+=dt
      const body=p.body,position=body.translation(),quaternion=body.rotation()
      const contactAge=p.firstTouch===null?0:p.elapsed-p.firstTouch
      const damping=contactAge>settleDampDelay?9:4
      const amplitude=p.firstTouch===null?.09:.09*Math.exp(-damping*contactAge)
      const phase=p.elapsed*(5+body.plainIndex*.37)+body.plainIndex*1.91
      rotation.setFromAxisAngle(rockX,amplitude*Math.sin(phase))
      quaternion.copy(p.rest).premultiply(rotation)
      rotation.setFromAxisAngle(rockZ,amplitude*.7*Math.sin(phase*.83+1.2))
      quaternion.premultiply(rotation)
      if(p.firstTouch===null){
        p.plainFallVelocity-=9.81*dt
        position.y+=p.plainFallVelocity*dt
        if(position.y-depth(p,quaternion)<=.00505){
          position.y=.005+depth(p,quaternion)
          p.plainFallVelocity=0
          p.firstTouch=p.elapsed
          p.atTouch=quaternion.clone()
        }
      }else position.y=.005+depth(p,quaternion)
      p.mesh.position.copy(position)
      p.mesh.quaternion.copy(quaternion)
      if(p.firstTouch===null)continue
      if(p.elapsed-p.firstTouch>settleDampDelay){
        body.setAngularDamping(settleAngularDamping)
        body.setLinearDamping(settleLinearDamping)
      }
      p.wobble=Math.max(p.wobble,quaternion.angleTo(p.atTouch))
      p.rock=Math.max(p.rock,quaternion.angleTo(p.rest))
      if(!p.anchor||position.distanceTo(p.anchor.pos)>.00045||quaternion.angleTo(p.anchor.q)>anchorAngleTolerance){
        p.anchor={pos:position.clone(),q:quaternion.clone(),time:p.elapsed}
      }
      if(p.elapsed-p.anchor.time>.14){
        body.sleep()
        p.settled=p.elapsed
        const low=new Vector3(),v=new Vector3()
        let n=0
        if(p.vertices instanceof Float32Array){
          for(let i=0;i<p.vertices.length;i+=3){
            v.set(p.vertices[i],p.vertices[i+1],p.vertices[i+2]).applyQuaternion(quaternion).add(position)
            if(v.y<.007){low.add(v);n++}
          }
        }else for(const vertex of p.vertices){
          v.copy(vertex).applyQuaternion(quaternion).add(position)
          if(v.y<.007){low.add(v);n++}
        }
        if(n)p.low=low.divideScalar(n)
      }
    }
  }
  return {step,drop,engine:'plain'}
}

export async function physics(pieces,options={}){
  if(!await rapierReady)return plainPhysics(pieces,options)
  return rapierPhysics(pieces,options)
}
