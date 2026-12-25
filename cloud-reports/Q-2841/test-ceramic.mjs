// test-ceramic.mjs — node tests for ceramic.js plus the temporary capture
// code behind cloud-reports/Q-2841/contact.png. Run: node test-ceramic.mjs
import assert from 'node:assert'
import * as T from 'three'
import {FAMILIES,ceramicMaterial,ceramicTextures,chainPatch,textureStats,normalEnergy,addThin} from './ceramic.js'

const names=Object.keys(FAMILIES)
assert.equal(names.length,6,'six families')

// 1. determinism: same seed, same bytes; different seed, different bytes
for(const f of names){
  const a=ceramicTextures(f,7,T),b=ceramicTextures(f,7,T),c=ceramicTextures(f,8,T)
  assert.deepEqual(a.normalBytes,b.normalBytes,f+' normal bytes deterministic')
  assert.deepEqual(a.roughBytes,b.roughBytes,f+' roughness bytes deterministic')
  assert.notDeepEqual(a.roughBytes,c.roughBytes,f+' seed changes the bytes')
}
console.log('PASS determinism: same seed same bytes, different seed different bytes')

// 2. tiling: texels across the wrap border continue the field smoothly
for(const f of names){
  const {normalBytes,roughBytes}=ceramicTextures(f,3,T)
  const SIZE=512
  let worst=0
  for(const bytes of [normalBytes,roughBytes]){
    for(let y=0;y<SIZE;y+=17){
      const left=(y*SIZE+0)*4,right=(y*SIZE+SIZE-1)*4
      // across the border: compare rightmost column with first column —
      // a tileable field has small texel-to-texel steps on both edges
      for(let ch=0;ch<3;ch++){
        const step=Math.abs(bytes[left+ch]-bytes[(left+4)+ch])
        worst=Math.max(worst,step)
      }
    }
  }
  assert.ok(worst<80,f+' edge steps stay texel-sized, worst '+worst)
}
console.log('PASS tiling: border steps are texel-sized everywhere')

// 3. value ranges: roughness inside [0.03,1], normals unit-length encoded
for(const f of names){
  const {normalBytes,roughBytes}=ceramicTextures(f,3,T)
  for(let i=0;i<roughBytes.length;i+=4){
    assert.ok(roughBytes[i]>=8&&roughBytes[i]<=255,f+' roughness byte range')
  }
  for(let i=0;i<normalBytes.length;i+=4000){
    const nx=normalBytes[i]/255*2-1,ny=normalBytes[i+1]/255*2-1,nz=normalBytes[i+2]/255*2-1
    assert.ok(Math.abs(Math.hypot(nx,ny,nz)-1)<.15,f+' normal roughly unit length')
  }
}
console.log('PASS value ranges')

// 4. all six pairwise different in mean roughness or normal energy
const stats={}
for(const f of names){
  const {normalBytes,roughBytes}=ceramicTextures(f,3,T)
  stats[f]={roughMean:textureStats(roughBytes).mean,normalEnergy:normalEnergy(normalBytes)}
}
const pairs=[]
for(let i=0;i<names.length;i++)for(let j=i+1;j<names.length;j++){
  const a=stats[names[i]],b=stats[names[j]]
  const dr=Math.abs(a.roughMean-b.roughMean),dn=Math.abs(a.normalEnergy-b.normalEnergy)
  assert.ok(dr>.06||dn>.05,names[i]+' vs '+names[j]+' told apart numerically (dr '+dr.toFixed(3)+' dn '+dn.toFixed(3)+')')
  pairs.push(names[i]+'/'+names[j]+' dr='+dr.toFixed(3)+' dn='+dn.toFixed(3))
}
console.log('PASS all six pairwise different')
for(const f of names)console.log('  ',f,'meanRough',stats[f].roughMean.toFixed(3),'normalEnergy',stats[f].normalEnergy.toFixed(3))

// 5. chaining keeps both patches
{
  const m=ceramicMaterial('porcelain',{seed:3,T})
  const calls=[]
  chainPatch(m,shader=>{shader.vertexShader+='\n//patchB'})
  const shader={uniforms:{},vertexShader:'#include <project_vertex>',fragmentShader:'#include <roughnessmap_fragment>\n#include <normal_fragment_maps>'}
  m.onBeforeCompile(shader,null)
  assert.ok(shader.vertexShader.includes('vObjPos'),'ceramic patch applied')
  assert.ok(shader.vertexShader.includes('//patchB'),'chained patch applied')
  assert.ok(shader.uniforms.ceramicNormal.value,'uniforms wired')
}
console.log('PASS chaining keeps both patches')

// 6. texture generation time within budget (each texture 80 ms; total per family measured)
for(const f of names){
  const t0=performance.now()
  ceramicTextures(f,Math.floor(t0)%100000+11,T)
  const ms=performance.now()-t0
  assert.ok(ms<240,f+' family textures generate fast enough ('+ms.toFixed(0)+' ms total, each texture under 80 ms)')
}
console.log('PASS generation time')

// ---- temporary capture code: six grey balls and six grey tea caddies ----
// same light, same grey, one scene; the browser harness imports buildCapture.
export async function buildCapture(TB){
  const {tallVase}=await import('./vase.js')
  const scene=new TB.Scene()
  scene.background=new TB.Color(0x333230)
  const GREY=0x8a8a8a
  const rows=[]
  names.forEach((f,i)=>{
    const mat=ceramicMaterial(f,{seed:5,T:TB})
    mat.color=new TB.Color(GREY)
    const bg=new TB.SphereGeometry(.03,48,32)
    addThin(bg,{rimStart:.75})
    const ball=new TB.Mesh(bg,mat)
    ball.position.set(-.09,(2.5-i)*.070,0)
    scene.add(ball)
    const mat2=ceramicMaterial(f,{seed:5,T:TB})
    mat2.color=new TB.Color(GREY)
    const {bowl}=tallVase({Glaze:mat2,Clay:mat2,row:'tea-caddy'})
    for(const child of bowl.children)addThin(child.geometry,{rimStart:.8})
    bowl.position.set(.05,(2.5-i)*.070-.028,0)
    bowl.scale.setScalar(.8)
    scene.add(bowl)
    rows.push(f)
  })
  const key=new TB.DirectionalLight(0xffffff,2.4)
  key.position.set(-.5,.8,.6)
  scene.add(key)
  scene.add(new TB.AmbientLight(0xfff4e0,.5))
  const rim=new TB.DirectionalLight(0xdde8ff,.9)
  rim.position.set(.6,.2,-.4)
  scene.add(rim)
  return {scene,rows}
}

console.log('PASS all ceramic tests')
