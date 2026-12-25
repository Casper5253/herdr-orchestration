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

// 2. tiling: real wrap continuity — the step across the border (last column
// to first column of the same row, last row to first row) must stay within
// the same range as interior texel steps
for(const f of names){
  const {normalBytes,roughBytes}=ceramicTextures(f,3,T)
  const SIZE=512
  for(const bytes of [normalBytes,roughBytes]){
    let sumInterior=0,nInterior=0,maxInterior=0,sumWrap=0,nWrap=0,maxWrap=0
    for(let y=0;y<SIZE;y++){
      for(let ch=0;ch<3;ch++){
        const at=x=>bytes[(y*SIZE+x)*4+ch]
        for(const x of [1,2,200,400]){
          const s=Math.abs(at(x)-at(x-1))
          sumInterior+=s;nInterior++;maxInterior=Math.max(maxInterior,s)
        }
        const w=Math.abs(at(0)-at(SIZE-1))
        sumWrap+=w;nWrap++;maxWrap=Math.max(maxWrap,w)
      }
    }
    for(let x=0;x<SIZE;x++){
      for(let ch=0;ch<3;ch++){
        const at=r=>bytes[(r*SIZE+x)*4+ch]
        const s=Math.abs(at(1)-at(0))
        sumInterior+=s;nInterior++;maxInterior=Math.max(maxInterior,s)
        const w=Math.abs(at(0)-at(SIZE-1))
        sumWrap+=w;nWrap++;maxWrap=Math.max(maxWrap,w)
      }
    }
    const meanI=sumInterior/nInterior,meanW=sumWrap/nWrap
    // a tileable field: border steps drawn from the same distribution —
    // means within 30%, worst border step within a texel-noise factor of the interior worst
    assert.ok(meanW<=meanI*1.3+1,f+' wrap mean '+meanW.toFixed(2)+' vs interior '+meanI.toFixed(2))
    assert.ok(maxWrap<=maxInterior*1.5+4,f+' wrap max '+maxWrap+' vs interior max '+maxInterior)
  }
}
console.log('PASS tiling: wrap-border steps match interior steps')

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

// 6. real per-texture timings: each map — normal and roughness — within 80 ms
for(const f of names){
  const {timings}=ceramicTextures(f,Math.floor(performance.now())%100000+11,T)
  assert.ok(timings.normalMs<80,f+' normal map '+timings.normalMs.toFixed(0)+' ms within 80')
  assert.ok(timings.roughMs<80,f+' roughness map '+timings.roughMs.toFixed(0)+' ms within 80')
  console.log('  ',f,'normalMs',timings.normalMs.toFixed(1),'roughMs',timings.roughMs.toFixed(1),'heightMs',timings.heightMs.toFixed(1))
}
console.log('PASS per-texture generation time')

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
