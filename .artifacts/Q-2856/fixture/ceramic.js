// ceramic.js — handcrafted ceramic material families for the Kintsugi game.
// Each family is one MeshPhysicalMaterial plus two generated textures (normal
// and roughness, 512², tileable, three detail sizes ≈ 20 mm / 4 mm / 0.4 mm),
// projected triplanarly in object space so the grain keeps the same metric
// size on every piece and never stretches. Deterministic per seed.
//
// The glaze thins at rims and edges through a vertex attribute `thin` (0..1);
// geometry without the attribute reads the WebGL constant default 0.
// addThin() computes it from a profile height fraction or curvature proxy.
//
// onBeforeCompile composes: chainPatch() chains another patch after the one
// already on the material, so the window light and this module both apply.

export const FAMILIES={
  porcelain:{color:0xf2efe9,rough:.14,clearcoat:1,clearcoatRoughness:.08,ior:1.5,sheen:0,desc:'glossy, clearcoat, very faint orange peel'},
  stoneware:{color:0x8d7c66,rough:.62,clearcoat:0,ior:1.5,sheen:.25,desc:'matte, speckled, soft hand-throwing rings'},
  terracotta:{color:0xa34e2c,rough:.85,clearcoat:0,ior:1.5,sheen:.45,desc:'dry, open pores, no coat'},
  tenmoku:{color:0x241611,rough:.16,clearcoat:.9,clearcoatRoughness:.12,ior:1.5,sheen:0,desc:'dark glaze, thick coat, thinning to rust at edges'},
  crackle:{color:0xcdd3c2,rough:.2,clearcoat:.7,clearcoatRoughness:.1,ior:1.5,sheen:0,desc:'glossy, fine crack net in the glaze'},
  clay:{color:0xb2956d,rough:.95,clearcoat:0,ior:1.5,sheen:.35,desc:'unglazed, sandy'},
}

// deterministic integer hash noise — same seed, same lattice, same bytes
function makeRng(seed){
  let s=(seed>>>0)||1
  return ()=>{
    s=(s+0x6D2B79F5)>>>0
    let t=Math.imul(s^(s>>>15),1|s)
    t=(t+Math.imul(t^(t>>>7),61|t))^t
    return ((t^(t>>>14))>>>0)/4294967296
  }
}
function lattice(seed,side){
  const rng=makeRng(seed)
  const out=new Float32Array(side*side)
  for(let i=0;i<out.length;i++)out[i]=rng()
  return out
}
// tileable value noise at integer frequency f over the unit square.
// lattice side equals the frequency, so wrapping is exact modulo arithmetic.
function valueNoise(lat,f,x,y){
  const fx=x*f,fy=y*f
  const x0=Math.floor(fx),y0=Math.floor(fy)
  let tx=fx-x0,ty=fy-y0
  tx=tx*tx*(3-2*tx);ty=ty*ty*(3-2*ty)
  const i0=x0%f,i1=(x0+1)%f,j0=y0%f,j1=(y0+1)%f
  const r0=i0+f*j0,r1=i1+f*j0,r2=i0+f*j1,r3=i1+f*j1
  const v00=lat[r0],v10=lat[r1],v01=lat[r2],v11=lat[r3]
  return v00+(v10-v00)*tx+(v01-v00)*ty+(v00-v10-v01+v11)*tx*ty
}

const SIZE=512
// multi-scale heightfield: detail at ~20 mm (f2), 4 mm (f10), 0.4 mm (f100)
// over one 40 mm tile — frequencies per tile 2 / 10 / 100.
function heightField(family,seed){
  const l2=lattice(seed*7+1,4),l10=lattice(seed*7+2,20),l100=lattice(seed*7+3,100),lBig=lattice(seed*7+4,96)
  const h=new Float32Array(SIZE*SIZE)
  const f2=new Float32Array(SIZE*SIZE),f10=new Float32Array(SIZE*SIZE),f100=new Float32Array(SIZE*SIZE),fB=new Float32Array(SIZE*SIZE)
  const p=FAMILIES[family]?family:'clay'
  for(let y=0;y<SIZE;y++)for(let x=0;x<SIZE;x++){
    const u=x/SIZE,v=y/SIZE,i=y*SIZE+x
    const n2=valueNoise(l2,2,u,v)-.5
    const n10=valueNoise(l10,10,u,v)-.5
    const n100=valueNoise(l100,100,u,v)-.5
    const nB=valueNoise(lBig,24,u,v)
    f2[i]=n2;f10[i]=n10;f100[i]=n100;fB[i]=nB
    let d=0
    if(p==='porcelain')d=n10*.5+n2*.3+n100*.3 // very faint orange peel
    else if(p==='stoneware')d=n10*.45+n100*.3+(nB>.93?.6:0)+n2*.15 // speckle dots on grain
    else if(p==='terracotta')d=n10*.5+n100*.35-(nB>.92?2.0:0) // open pores: sparse deep pits
    else if(p==='tenmoku')d=n2*.12+n10*.08 // thick, almost glassy
    else if(p==='crackle'){
      // ridged network: the crack runs along zero crossings — large ~8 mm cells
      // from a freq-5 field so the net still reads at presentation scale, plus a
      // finer secondary web; thin sharp grooves, almost no grain
      const n5=valueNoise(l10,5,u,v)-.5
      const ridge=Math.max(0,1-Math.abs(n5*1.7)*30)+Math.max(0,1-Math.abs(nB-.5)*52)*.45
      d=-Math.min(1,ridge)*1.05+n100*.015
    }
    else d=n100*.7+n10*.3+n2*.1 // clay: sandy
    h[i]=d
  }
  return {h,f2,f10,f100,fB}
}
function normalFromHeight(h,strength){
  const out=new Uint8Array(SIZE*SIZE*4)
  const at=(x,y)=>h[((y+SIZE)%SIZE)*SIZE+((x+SIZE)%SIZE)]
  for(let y=0;y<SIZE;y++)for(let x=0;x<SIZE;x++){
    const dx=(at(x+1,y)-at(x-1,y))*strength
    const dy=(at(x,y+1)-at(x,y-1))*strength
    const inv=1/Math.sqrt(dx*dx+dy*dy+1)
    const i=(y*SIZE+x)*4
    out[i]=(((-dx*inv)*.5+.5)*255+.5)|0
    out[i+1]=(((-dy*inv)*.5+.5)*255+.5)|0
    out[i+2]=((inv*.5+.5)*255+.5)|0
    out[i+3]=255
  }
  return out
}
function roughField(family,seed,h,fields){
  const base=FAMILIES[family].rough
  const {f10,f100,fB}=fields
  const out=new Uint8Array(SIZE*SIZE*4)
  for(let i=0;i<SIZE*SIZE;i++){
    const n10=f10[i],n100=f100[i],nB=fB[i]
    let r=base
    if(family==='porcelain')r=base+n100*.04+n10*.03
    else if(family==='stoneware')r=base+n10*.08+n100*.05+(nB>.9?.1:0)
    else if(family==='terracotta')r=Math.min(1,base+n100*.06+(h[i]<-.5?.05:0))
    else if(family==='tenmoku')r=base+n10*.05+n100*.02
    else if(family==='crackle'){
      const groove=Math.max(0,-h[i])
      r=base+n100*.015+groove*.34 // cracks read in the roughness, not as black lines
    }
    else r=base+n100*.05
    r=Math.max(.03,Math.min(1,r))
    const byte=(r*255+.5)|0
    const j=i*4
    out[j]=out[j+1]=out[j+2]=byte
    out[j+3]=255
  }
  return out
}

const texCache=new Map()
export function ceramicTextures(family,seed=1,T){
  const key=family+':'+seed
  if(texCache.has(key))return texCache.get(key)
  const t0=performance.now()
  const fields=heightField(family,seed)
  const h=fields.h
  const heightMs=performance.now()-t0
  const t1=performance.now()
  const normalBytes=normalFromHeight(h,family==='crackle'?2.2:1.6)
  const normalMs=performance.now()-t1
  const t2=performance.now()
  const roughBytes=roughField(family,seed,h,fields)
  const roughMs=performance.now()-t2
  const normal=new T.DataTexture(new Uint8Array(normalBytes),SIZE,SIZE)
  const roughness=new T.DataTexture(new Uint8Array(roughBytes),SIZE,SIZE)
  for(const t of [normal,roughness]){
    t.wrapS=t.wrapT=T.RepeatWrapping
    t.needsUpdate=true
  }
  const ms=performance.now()-t0
  const out={normal,roughness,height:h,ms,normalBytes,roughBytes,timings:{heightMs,normalMs,roughMs}}
  texCache.set(key,out)
  return out
}

// statistics used by the tests and the contact sheet numbers
export function textureStats(bytes){
  let sum=0,sumSq=0,e=0
  const n=bytes.length/4
  for(let i=0;i<bytes.length;i+=4){
    const v=bytes[i]/255
    sum+=v;sumSq+=v*v
    e+=Math.abs(bytes[i]-bytes[i+4]||0)
  }
  return {mean:sum/n,variance:sumSq/n-(sum/n)**2}
}
export function normalEnergy(bytes){
  let e=0,n=0
  for(let i=0;i<bytes.length;i+=4){
    const nx=bytes[i]/255*2-1,ny=bytes[i+1]/255*2-1
    e+=Math.hypot(nx,ny);n++
  }
  return e/n
}

// chain another onBeforeCompile patch after the one already installed —
// the window light patches these materials too; today the last patch wins,
// and chaining keeps both.
export function chainPatch(material,patch){
  const prev=material.onBeforeCompile
  material.onBeforeCompile=(shader,renderer)=>{
    if(prev)prev(shader,renderer)
    patch(shader,renderer)
  }
  // every chained patch is a different program — the key must grow with the
  // chain or the shader cache collapses the variants back into one. The
  // identity is fixed once here at chain time: reading the key must never
  // change it, or repeated lookups mint fresh programs.
  const prevKey=material.customProgramCacheKey?material.customProgramCacheKey.bind(material):()=>''
  chainPatch._n=(chainPatch._n??0)+1
  const suffix='+p'+chainPatch._n
  material.customProgramCacheKey=()=>prevKey()+suffix
  material.needsUpdate=true
  return material
}

const TRIPLANAR_VERT=`
#include <project_vertex>
vObjPos=transformed;
vObjNormal=normal;`
const TRIPLANAR_FRAG=`
// object-space triplanar in metres: 40 mm tile on every piece, no stretching
vec3 tw=abs(vObjNormal);
tw=pow(tw,vec3(4.));
tw/=(tw.x+tw.y+tw.z);
vec3 sp=vObjPos/0.04;
vec4 nX=texture2D(ceramicNormal,sp.zy);
vec4 nY=texture2D(ceramicNormal,sp.xz);
vec4 nZ=texture2D(ceramicNormal,sp.xy);
vec3 nT=(nX*tw.x+nY*tw.y+nZ*tw.z).xyz*2.-1.;
vec4 rX=texture2D(ceramicRough,sp.zy);
vec4 rY=texture2D(ceramicRough,sp.xz);
vec4 rZ=texture2D(ceramicRough,sp.xy);
float rT=(rX*tw.x+rY*tw.y+rZ*tw.z).r;
`

function ceramicPatch(family){
  return shader=>{
    shader.uniforms.ceramicNormal={value:null}
    shader.uniforms.ceramicRough={value:null}
    shader.vertexShader='varying vec3 vObjPos;\nvarying vec3 vObjNormal;\nattribute float thin;\nvarying float vThin;\n'+
      shader.vertexShader.replace('#include <project_vertex>',TRIPLANAR_VERT+'\nvThin=thin;')
    shader.fragmentShader='uniform sampler2D ceramicNormal;\nuniform sampler2D ceramicRough;\nvarying vec3 vObjPos;\nvarying vec3 vObjNormal;\nvarying float vThin;\n'+
      shader.fragmentShader
        .replace('#include <roughnessmap_fragment>',`#include <roughnessmap_fragment>
        ${TRIPLANAR_FRAG}
        float thinAmt=vThin;
        float ring=${family==='stoneware'?'sin(vObjPos.y*785.4)*.5+.5':'0.'};
        roughnessFactor=clamp(rT${family==='stoneware'?'+ring*.17':''}${family==='tenmoku'?'+thinAmt*.38':family==='crackle'?'+thinAmt*.06':''},0.03,1.0);`)
        .replace('#include <normal_fragment_maps>',`#include <normal_fragment_maps>
        {
          vec3 pert=nT*vec3(${family==='tenmoku'?'0.35':family==='porcelain'?'0.5':'1.0'});
          // safe orthonormal basis — never degenerate, even at the poles
          vec3 t1=normalize(abs(normal.y)>.9?cross(normal,vec3(1.,0.,0.)):cross(normal,vec3(0.,1.,0.)));
          vec3 t2=normalize(cross(normal,t1));
          normal=normalize(normal+pert.x*t1+pert.y*t2);
          ${family==='stoneware'?'normal=normalize(normal+vec3(0.,cos(vObjPos.y*785.4)*.13,0.));':''}
          ${family==='tenmoku'?'diffuseColor.rgb=mix(diffuseColor.rgb,diffuseColor.rgb*vec3(1.6,.9,.6),thinAmt);':''}
        }`)
  }
}

export function ceramicMaterial(family,{map,seed=1,T}={}){
  if(!FAMILIES[family])throw Error('unknown ceramic family '+family)
  if(!T)throw Error('ceramicMaterial needs T (the three module)')
  const def=FAMILIES[family]
  const tex=ceramicTextures(family,seed,T)
  const material=new T.MeshPhysicalMaterial({
    color:def.color,
    roughness:def.rough,
    metalness:0,
    clearcoat:def.clearcoat??0,
    clearcoatRoughness:def.clearcoatRoughness??.1,
    ior:def.ior??1.5,
    sheen:def.sheen??0,
    map:map??null,
  })
  material.userData.ceramic={family,seed,ms:tex.ms}
  // without a distinct cache key three reuses the first compiled program for
  // every MeshPhysicalMaterial — the per-family injected shader strings would
  // collide and all families would render with one variant
  material.customProgramCacheKey=()=>'ceramic-'+family
  const patch=ceramicPatch(family)
  chainPatch(material,(shader)=>{
    patch(shader)
    shader.uniforms.ceramicNormal.value=tex.normal
    shader.uniforms.ceramicRough.value=tex.roughness
  })
  return material
}

// thin (0..1) per vertex: 0 in the body, 1 at the rim and sharp curvature.
// heightFn optional — fraction of profile height at which thinning starts.
export function addThin(geometry,{rimStart=.8}={}){
  const pos=geometry.attributes.position
  let min=Infinity,max=-Infinity
  for(let i=0;i<pos.count;i++){const y=pos.getY(i);if(y<min)min=y;if(y>max)max=y}
  const thin=new Float32Array(pos.count)
  for(let i=0;i<pos.count;i++){
    const f=(pos.getY(i)-min)/(max-min||1)
    thin[i]=Math.max(0,Math.min(1,(f-rimStart)/(1-rimStart)))
  }
  geometry.setAttribute('thin',new (Object.getPrototypeOf(pos).constructor)(thin,1))
  return geometry
}
