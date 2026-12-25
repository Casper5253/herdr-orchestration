import {RoundedBoxGeometry} from 'three/addons/geometries/RoundedBoxGeometry.js'
import * as T from 'three'
export function tool(scene,camera){
  const root=new T.Group()
  const groups=[new T.Group(),new T.Group(),new T.Group()]
  root.add(...groups)
  scene.add(root)
  function part(i,y,geom,color,metalness=0){
    const m=new T.Mesh(geom,new T.MeshStandardMaterial({color,metalness,roughness:.38}))
    m.position.y=y
    groups[i].add(m)
  }
  for(const i of [0,2]){
    part(i,38,new T.CylinderGeometry(1.7,2.2,48,20),i?0x512821:0x822c1d)
    part(i,13,new T.CylinderGeometry(2.2,i?3:1.8,6,20),0xb9985c,.78)
    part(i,5,new T.CylinderGeometry(i?3:1.8,i?5:.12,10,20),i?0xffd574:0x421a11)
  }
  part(1,23,new RoundedBoxGeometry(19,20,12,3,3),0x8c4731)
  part(1,25,new RoundedBoxGeometry(20,8,13,3,2),0xd0a06d)
  part(1,10,new T.CylinderGeometry(6,2,9,16),0xb9985c,.75)
  part(1,3,new T.CylinderGeometry(1.4,1.9,7,10),0xbb6130)
  const stream=groups[1].children.at(-1)
  for(let k=0;k<10;k++){
    const tuft=new T.Mesh(new T.CylinderGeometry(.29,.49,9,5),new T.MeshStandardMaterial({color:k%2?0xe0a84e:0xfde2a3}))
    tuft.position.set((k-4.5)*.95,4,2.6)
    tuft.rotation.z=(k-4.5)*.048
    groups[2].add(tuft)
  }
  const q=new T.Quaternion().setFromEuler(new T.Euler(.46,0,-.72))
  const direction=new T.Vector3()
  const spectre=groups[2].clone(true)
  spectre.traverse(m=>{
    if(m.isPoints)m.visible=false
    if(m.material){
      m.material=m.material.clone()
      m.material.transparent=true
      m.material.opacity=.48
      m.material.depthWrite=false
    }
    m.renderOrder=5
  })
  spectre.visible=false
  scene.add(spectre)
  function place(object,p){
    direction.set(p.x/innerWidth*2-1,1-p.y/innerHeight*2,.5).unproject(camera).sub(camera.position)
    object.position.copy(camera.position).addScaledVector(direction,.29/direction.length())
    object.scale.setScalar(.0006)
    object.quaternion.copy(camera.quaternion).multiply(q)
  }
  return {
    hide(){root.visible=false},
    hideGhost(){spectre.visible=false},
    ghost(p){
      spectre.visible=true
      place(spectre,p)
      spectre.translateY(.006)
    },
    show(i,p,held){
      root.visible=true
      groups.forEach((g,k)=>g.visible=k===i)
      place(root,p)
      stream.visible=held
      if(!held)root.translateY(.006)
    }
  }
}
