// test-ceramic.mjs — node tests for ceramic.js plus the temporary capture
// code behind cloud-reports/Q-2841/contact.png. Run: node test-ceramic.mjs
import assert from 'node:assert'
import * as T from 'three'
import {FAMILIES,ceramicMaterial,ceramicTextures,chainPatch,textureStats,normalEnergy,addThin} from './ceramic.js'

const names=Object.keys(FAMILIES)
assert.equal(names.length,6,'six families')

// 1. determinism: same seed, same bytes — across INDEPENDENT module instances
// with their own texture caches, not same-object comparisons
for(const f of names){
  const fresh1=await import('./ceramic.js?fresh1-'+f)
  const fresh2=await import('./ceramic.js?fresh2-'+f)
  const a=fresh1.ceramicTextures(f,7,T),b=fresh2.ceramicTextures(f,7,T),c=ceramicTextures(f,8,T)
  assert.notEqual(a,b,f+' instances independent')
  assert.deepEqual(a.normalBytes,b.normalBytes,f+' normal bytes deterministic across fresh caches')
  assert.deepEqual(a.roughBytes,b.roughBytes,f+' roughness bytes deterministic across fresh caches')
  assert.notDeepEqual(a.roughBytes,c.roughBytes,f+' seed changes the bytes')
}
console.log('PASS determinism: same seed same bytes across fresh module caches')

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

// 5b. real Three r180 program keys: stable on repeated reads, distinct across
// families, growing when chained — and both ceramic uniforms passed
{
  const keys={}
  for(const f of names){
    const m=ceramicMaterial(f,{seed:3,T})
    const k1=m.customProgramCacheKey()
    const k2=m.customProgramCacheKey()
    assert.equal(k1,k2,f+' key stable across repeated reads')
    keys[f]=k1
  }
  const uniq=new Set(Object.values(keys))
  assert.equal(uniq.size,6,'six distinct program keys, got '+uniq.size)
  const m=ceramicMaterial('porcelain',{seed:3,T})
  const before=m.customProgramCacheKey()
  chainPatch(m,()=>{})
  const after1=m.customProgramCacheKey()
  const after2=m.customProgramCacheKey()
  assert.equal(after1,after2,'chained key stable across reads')
  assert.notEqual(before,after1,'chain grows the key')
  chainPatch(m,()=>{})
  assert.notEqual(m.customProgramCacheKey(),after1,'second chain grows again')
  assert.equal(m.customProgramCacheKey(),m.customProgramCacheKey(),'still stable')
  // both uniforms passed with live texture values
  const shader={uniforms:{},vertexShader:'#include <project_vertex>',fragmentShader:'#include <roughnessmap_fragment>\n#include <normal_fragment_maps>'}
  m.onBeforeCompile(shader,null)
  assert.ok(shader.uniforms.ceramicNormal.value?.isDataTexture,'ceramicNormal uniform is a live DataTexture')
  assert.ok(shader.uniforms.ceramicRough.value?.isDataTexture,'ceramicRough uniform is a live DataTexture')
}
console.log('PASS program keys distinct, stable, chaining; both uniforms live')

// 5c. verify poles: the safe orthonormal basis never degenerates — replicate
// the exact shader math in JS across the pole normals and a grid of directions
{
  const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
  const len=v=>Math.sqrt(v[0]*v[0]+v[1]*v[1]+v[2]*v[2])
  const norm=v=>{const l=len(v);return v.map(x=>x/l)}
  let worst=0,tested=0
  const check=n=>{
    // GLSL: abs(normal.y)>.9 ? cross(normal,(1,0,0)) : cross(normal,(0,1,0))
    const t1raw=Math.abs(n[1])>.9?cross(n,[1,0,0]):cross(n,[0,1,0])
    const l1=len(t1raw)
    assert.ok(l1>.1,'basis nonzero at normal '+n+' len '+l1)
    const t1=norm(t1raw)
    const t2=norm(cross(n,t1))
    assert.ok(Math.abs(len(t2)-1)<1e-9,'t2 unit')
    tested++
  }
  check([0,1,0]);check([0,-1,0]);check([1,0,0]);check([-1,0,0]);check([0,0,1]);check([0,0,-1])
  check([0,.99999,.0044].map((x,i,a)=>x/len([0,.99999,.0044])))
  for(let i=0;i<200;i++){
    const th=Math.PI*2*(i/200),ph=Math.PI*((i*7)%199)/199
    check([Math.sin(ph)*Math.cos(th),Math.cos(ph),Math.sin(ph)*Math.sin(th)])
  }
  assert.ok(tested>200,'pole grid tested')
}
console.log('PASS pole verification: safe basis nonzero at poles and across sphere')

// 6. real timings, shared heightfield included in each measurement: fresh
// cold (first touches in a fresh module instance) and warm misses, each under 80
for(const f of names){
  const fresh=await import('./ceramic.js?cold-'+f)
  const cold=fresh.ceramicTextures(f,7,T) // fresh module, own cache — genuine cold miss
  assert.ok(cold.timings.heightMs+cold.timings.normalMs<80,f+' cold height+normal '+(cold.timings.heightMs+cold.timings.normalMs).toFixed(1)+' ms')
  assert.ok(cold.timings.heightMs+cold.timings.roughMs<80,f+' cold height+rough '+(cold.timings.heightMs+cold.timings.roughMs).toFixed(1)+' ms')
  const warm=ceramicTextures(f,Math.floor(performance.now())%100000+11,T)
  assert.ok(warm.timings.heightMs+warm.timings.normalMs<80,f+' warm height+normal '+(warm.timings.heightMs+warm.timings.normalMs).toFixed(1))
  assert.ok(warm.timings.heightMs+warm.timings.roughMs<80,f+' warm height+rough '+(warm.timings.heightMs+warm.timings.roughMs).toFixed(1))
  console.log('  ',f,'cold h+n',(cold.timings.heightMs+cold.timings.normalMs).toFixed(1),'h+r',(cold.timings.heightMs+cold.timings.roughMs).toFixed(1),'| warm h+n',(warm.timings.heightMs+warm.timings.normalMs).toFixed(1),'h+r',(warm.timings.heightMs+warm.timings.roughMs).toFixed(1))
}
console.log('PASS timings: cold and warm height+normal / height+rough under 80 ms')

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
