import * as T from 'three'
import {mergeGeometries} from 'three/addons/utils/BufferGeometryUtils.js'

// Local dimensions in millimetres.
export function sprig(){
  const parts=[]
  function add(geometry,tint,x=0,y=0,z=0){
    geometry.translate(x,y,z)
    const count=geometry.attributes.position.count
    const colors=new T.BufferAttribute(new Float32Array(count*3),3)
    const c=new T.Color(tint)
    for(let i=0;i<count;i++) colors.setXYZ(i,c.r,c.g,c.b)
    geometry.setAttribute('color',colors)
    parts.push(geometry)
  }
  function stem(points,r){
    const curve=new T.CatmullRomCurve3(points.map(p=>new T.Vector3(...p)))
    add(new T.TubeGeometry(curve,20,r,8),0x56271d)
  }
  stem([[-260,6,70],[-209,4,44],[-190,3,25],[-162,4,10],[-136,6,-26]],2)
  stem([[-190,4,25],[-175,6,28],[-155,5,22],[-143,6,24]],1.1)
  stem([[-162,4,10],[-167,4,-7],[-181,6,-22]],1)
  function blade(x,y,z,a,length,width,c,curl){
    const geo=new T.PlaneGeometry(1,1,10,8)
    const p=geo.attributes.position
    for(let i=0;i<p.count;i++){
      const u=p.getX(i)+.5,v=p.getY(i)*2
      const w=Math.pow(Math.max(.001,Math.sin(u*Math.PI)),curl > .4 ? .52 : .75)
      p.setXYZ(i,length*u,width*(curl*u*u+v*v*w*.26+Math.sin(u*3)*.23),v*w*width)
    }
    geo.computeVertexNormals()
    geo.rotateY(a)
    add(geo,c,x,y,z)
  }
  for(const [x,z,a] of [[-192,25,2],[-180,27,-1.18],[-178,26,-.75],[-155,22,.36],[-167,-5,2.58],[-151,-7,1.75],[-151,-6,.47],[-213,47,-.72]]){
    blade(x,4,z,a,34,7,Math.cos(a)>0?0x57752d:0x314f2c,.23)
  }
  function flower(x,z,r){
    const colors=[0xffb7a9,0xef8c87,0xfda294,0xfbb6a6,0xed7979]
    for(let i=0;i<5;i++)blade(x,6,z,x+i*1.257,r,r*.49,colors[i],.65)
    add(new T.SphereGeometry(2.3,8,6),0x9c332a,x,7,z)
    for(let i=0;i<9;i++)add(new T.SphereGeometry(.65,6,4),0xffcd69,x+Math.cos(i*.7)*2.6,9+Math.sin(i),z+Math.sin(i*.7)*2.6)
  }
  flower(-143,24,13)
  flower(-136,-26,10)
  flower(-181,-22,12)
  flower(-175,11,15)
  flower(-193,29,11)
  for(const [x,z,a,h] of [[-134,49,1,.55],[-121,44,-1,.5],[-88,62,.44,5.2],[76,-104,.9,.5]]){
    blade(x,h,z,a,11,5,0xffaba0,.14)
  }
  const mesh=new T.Mesh(mergeGeometries(parts),new T.MeshStandardMaterial({
    vertexColors:true,roughness:.62,side:T.DoubleSide
  }))
  mesh.scale.setScalar(.001)
  mesh.castShadow=mesh.receiveShadow=true
  return mesh
}
