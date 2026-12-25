import * as T from 'three'

const magic=0x3150544b

function readPart(buffer,offset,type,count){
  return new type(buffer,offset,count)
}

export function parsePackedPiece(buffer,url='packed piece'){
  const view=new DataView(buffer)
  if(buffer.byteLength<12||view.getUint32(0,true)!==magic)throw new Error('bad packed piece: '+url)
  const headerLength=view.getUint32(4,true)
  const headerText=new TextDecoder().decode(new Uint8Array(buffer,8,headerLength))
  const header=JSON.parse(headerText)
  if(header.format!=='mend-piece-v2')throw new Error('bad packed piece format: '+url)
  const dataStart=(8+headerLength+3)&~3
  const group=new T.Group()
  for(const meta of header.meshes){
    const base=dataStart+meta.offset
    const position=readPart(buffer,base,Float32Array,meta.vertexCount*3)
    let offset=base+meta.vertexCount*12
    const normal=readPart(buffer,offset,Float32Array,meta.vertexCount*3)
    offset+=meta.vertexCount*12
    const uv=readPart(buffer,offset,Float32Array,meta.vertexCount*2)
    offset+=meta.vertexCount*8
    const index=readPart(buffer,offset,Uint32Array,meta.indexCount)
    offset+=meta.indexCount*4
    const points=readPart(buffer,offset,Float32Array,meta.pointCount*3)
    offset+=meta.pointCount*12
    const hull=readPart(buffer,offset,Float32Array,meta.hullCount*3)
    const geometry=new T.BufferGeometry()
    geometry.setAttribute('position',new T.BufferAttribute(position,3))
    geometry.setAttribute('normal',new T.BufferAttribute(normal,3))
    geometry.setAttribute('uv',new T.BufferAttribute(uv,2))
    geometry.setIndex(new T.BufferAttribute(index,1))
    for(const groupMeta of meta.groups)geometry.addGroup(...groupMeta)
    const materials=meta.materials.map(name=>{
      const material=new T.MeshStandardMaterial()
      material.name=name
      return material
    })
    const mesh=new T.Mesh(geometry,materials.length===1?materials[0]:materials)
    mesh.name=meta.name
    mesh.position.fromArray(meta.position)
    if(meta.quaternion)mesh.quaternion.fromArray(meta.quaternion)
    if(meta.scale)mesh.scale.fromArray(meta.scale)
    mesh.userData.physicsPositions=points
    mesh.userData.hullPositions=hull
    group.add(mesh)
  }
  group.userData.packedPiece=header
  return group
}
