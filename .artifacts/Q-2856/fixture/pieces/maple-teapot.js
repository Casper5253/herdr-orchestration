// 11 · Maple teapot. Low sencha pot: ash cream, one five-point maple leaf in
// vermilion centred across the front cut, its side veins stopping 2 mm short
// of the join so the gold seam completes the leaf as a single midrib.
// Climbing hollow spout at 67.5° wholly on shard 2, tapered side grip at
// 157.5° wholly on shard 4 — both thumb-worn plain, leaf off the attachments.
// Nine shards: eight shoulder splits release the base.
// Paint wraps once around the wall; inside and outside are separate faces.
// All variation slower than 8 texels per wave; strokes are single curves
// with tapering width, designed in millimetre space.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const lin=c=>Math.pow(c,2.2),unlin=c=>Math.pow(c,1/2.2)
const CREAM=hex('#EEDCBD').map(lin),LEAF=hex('#AC3629').map(lin),VEIN=hex('#7e241c').map(lin)

const HEIGHT=.071,BASEY=-.035

// distance in mm from a point to a tapering brush stroke along a quadratic
// curve; negative when inside the stroke. width profile swells then lifts.
function stroke(x,y,x0,y0,cx,cy,x1,y1,w0,w1){
  let best=1e9
  for(let k=0;k<=28;k++){
    const t=k/28
    const px=(1-t)*(1-t)*x0+2*(1-t)*t*cx+t*t*x1
    const py=(1-t)*(1-t)*y0+2*(1-t)*t*cy+t*t*y1
    const w=(w0+(w1-w0)*t)*(0.35+0.65*Math.sin(Math.PI*Math.min(1,t*1.15)))
    best=Math.min(best,Math.hypot(x-px,y-py)-w/2)
  }
  return best
}

// one maple leaf centred at angular mm 0 (the front cut), belly heights.
// five pointed lobes fan upward; a short stem drops below.
function leaf(x,y){
  // five palmate lobes fanning from the leaf heart, broad enough to overlap
  // near the base like a real maple leaf; widths swell mid-stroke
  let d=1e9
  for(const s of [-1,1]){
    // basal lobes spread outward and slightly up
    d=Math.min(d,stroke(x,y, s*2.5,28.5, s*12,31.5, s*21.5,34.5, 12.5,1.6))
    // inner lateral lobes
    d=Math.min(d,stroke(x,y, s*2,28.5, s*9.5,38, s*15,46.5, 12,1.7))
  }
  // central lobe, two halves so the gold midrib runs unbroken
  for(const s of [-1,1])d=Math.min(d,stroke(x,y, s*1.8,29, s*3,40, s*1.7,53, 11.5,1.6))
  // stem
  d=Math.min(d,stroke(x,y, 0,27.5, .5,22, 1,16, 3.4,1.7))
  return d
}
function veins(x,y){
  const ax=Math.abs(x)
  if(ax<2)return 1e9 // side veins stop 2 mm short of the join
  let d=1e9
  for(const s of [-1,1]){
    d=Math.min(d,stroke(x,y, s*1.5,29, s*10,30.5, s*18,31.5, 1.6,.8))
    d=Math.min(d,stroke(x,y, s*1.5,29.5, s*7.5,36.5, s*12,43.5, 1.6,.8))
    d=Math.min(d,stroke(x,y, s*1.5,30, s*2.5,38, s*1.8,48, 1.5,.7))
  }
  return d
}
function face(withLeaf){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const u=(i+.5)/size,v=1-(j+.5)/size
      const a=u*Math.PI*2,y=v*HEIGHT*1000
      // cream ground, slow broad brush variation — integer cycles in a
      const strokeNoise=.5+.5*Math.sin(a+y*.023+1.4*Math.sin(y*.013))
      const patch=.5+.5*Math.sin(2*a-y*.017+1.1)
      let col=CREAM.map(c=>c*(1+(strokeNoise-.5)*.05+(patch-.5)*.045))
      // No stroke reaches past 28 mm sideways, nor below 14 or above 59 mm: skip the cream around the leaf.
      if(withLeaf&&y>14&&y<59&&Math.abs(u-.5)*339<28){
        // angular mm from the front cut: circumference at the belly ≈ 339 mm
        const xmm=(u-.5)*339
        const dx=Math.abs(xmm)>170?(Math.abs(xmm)-339):xmm // wrap-safe, never used near ±170
        const dl=leaf(dx,y)
        if(dl<0){
          const tone=.95+.05*Math.sin(a+y*.021)
          col=mix(col,LEAF.map(c=>c*tone),smooth(0,.8,-dl))
        }
        const dv=veins(dx,y)
        if(dv<0)col=mix(col,VEIN,smooth(0,.5,-dv))
      }
      const rgb=col.map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}
const outside=face(true),inside=face(false)

// hollow spout at 67.5°, the sheet's three points, path starting inside the
// pot so the tube leaves the belly at a slant. mm above the base.
const SPOUT=[[24,25],[42,30],[57,38],[68,49],[76,61],[82,73]].map(([x,h])=>[x/1000,BASEY+h/1000])
const SPA=67.5*Math.PI/180
// tapered side grip at 157.5°, 53 mm long, slight upward slant
const GRIP=[[47,40],[62,41],[80,44],[103,47]].map(([x,h])=>[x/1000,BASEY+h/1000])
const GRA=157.5*Math.PI/180

export default {
  route:'maple-teapot', order:150, flowers:false,
  attach:[
    {shard:2, tube:{path:SPOUT, angle:SPA, radius:[.0145,.0052], wall:.0014},
      colour:{x:Math.sin(SPA)*.052, y:BASEY+.035, z:Math.cos(SPA)*.052}},
    {shard:4, tube:{path:GRIP, angle:GRA, radius:[.012,.0085], solid:true},
      colour:{x:Math.sin(GRA)*.052, y:BASEY+.038, z:Math.cos(GRA)*.052}},
  ],
  paint:{
    size:1024, inside, outside, wrap:true,
    projection:({x,y,z})=>{
      let u=Math.atan2(x,z)/(Math.PI*2)+.5
      u=u-Math.floor(u)
      return [u,Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))]
    }
  },
  row:{
    label:'Maple teapot', noun:'teapot', strips:8, width:10, length:26, baseCut:.1, baseY:-.035,
    stops:[[0,0,0],[.1,.024,0],[.24,.043,.009],[.47,.054,.03],[.68,.049,.05],[.91,.032,.066],[1,.031,.071]],
    cuts:{base:.03,baseFreq:2,basePhase:.4,wave:.022,waveFreq:6,wavePhase:2},
    slots:[[-.161,.076],[-.145,-.005],[-.141,-.09],[-.046,-.114],[.047,-.114],[.138,-.087],[.148,-.004],[.149,.079],[0,.108]],
    angles:[-50,35,55,-25,40,-45,30,-35,60],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:1,
    radius:.0019, tolerance:2.5, wall:.004,
    gold:{width:1.2,lip:0,foot:1}
  }
}
