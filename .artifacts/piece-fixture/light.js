import * as T from 'three'

// Project a soft screen of leaves across all surfaces along the key direction.
export function windowLight(scene, screen) {
  const lights=T.ShaderChunk.lights_fragment_begin.replace(
    'getDirectionalLightInfo( directionalLight, directLight );',
    `getDirectionalLightInfo( directionalLight, directLight );
    directLight.color *= texture2D(screenMap,windowUV).r;`)
  scene.traverse(obj=>{
    if(!obj.isMesh)return
    for(const m of [obj.material].flat()){
      if(!m.isMeshStandardMaterial)continue
      m.onBeforeCompile=shader=>{
        shader.uniforms.screenMap={value:screen}
        shader.vertexShader='varying vec2 windowUV;\n'+shader.vertexShader.replace(
          '#include <project_vertex>',`#include <project_vertex>
          vec3 ws=(modelMatrix*vec4(transformed,1.)).xyz;
          windowUV=(ws.xz+ws.y*vec2(.718,.436))/.64+.5;`)
        shader.fragmentShader='uniform sampler2D screenMap; varying vec2 windowUV;\n'+
          shader.fragmentShader.replace('#include <lights_fragment_begin>',lights)
      }
    }
  })
}

export function contact(scene,x,y,z,w,h,alpha){
  const canvas=document.createElement('canvas')
  canvas.width=canvas.height=128
  const ctx=canvas.getContext('2d')
  const gradient=ctx.createRadialGradient(64,64,0,64,64,64)
  gradient.addColorStop(0,'#160b0aff')
  gradient.addColorStop(.42,'#160b0ac0')
  gradient.addColorStop(.68,'#160b0a40')
  gradient.addColorStop(1,'#160b0a00')
  ctx.fillStyle=gradient
  ctx.fillRect(0,0,128,128)
  const mesh=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({
    color:0x110702,map:new T.CanvasTexture(canvas),transparent:true,depthWrite:false,opacity:alpha
  }))
  mesh.position.set(x,y,z)
  mesh.rotation.x=-Math.PI/2
  scene.add(mesh)
  return mesh
}
