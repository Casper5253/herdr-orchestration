// 14 · Box teapot body. Squat handleless pot: cream body with a persimmon
// lip band and a teal foot band, both reading at shelf size, gold crossing
// both colours. Five shards: four quarters and the foot.
// Paint wraps once around the wall; separate inside and outside faces.
// All variation slower than 8 texels per wave.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const lin=c=>Math.pow(c,2.2),unlin=c=>Math.pow(c,1/2.2)
const CREAM=hex('#F7E5CB').map(lin),PERSIMMON=hex('#B44736').map(lin),TEAL=hex('#317474').map(lin)

const HEIGHT=.062,BASEY=-.031

function outside(row,size){
  const data=new Uint8ClampedArray(size*size*4)
  for(let j=0;j<size;j++)for(let i=0;i<size;i++){
    const u=(i+.5)/size,v=1-(j+.5)/size
    const a=u*Math.PI*2,y=v*HEIGHT*1000 // angle and height in mm; all sines integer cycles in a so the wrap join is continuous
    // cream ground, slow broad brush variation
    const stroke=.5+.5*Math.sin(a+y*.029+1.5*Math.sin(y*.017))
    const patch=.5+.5*Math.sin(2*a-y*.019+1.2)
    let col=CREAM.map(c=>c*(1+(stroke-.5)*.06+(patch-.5)*.05))
    // persimmon lip band: brushed on with a slightly uneven lower edge —
    // the edge wanders slowly around the pot, never mechanical
    const lipEdge=52+2.2*Math.sin(a+0.7)+1.1*Math.sin(2*a+2.1)
    const lip=smooth(lipEdge,lipEdge+2.5,y)
    // teal foot band: the same hand, rising unevenly from the base
    const footEdge=21+1.8*Math.sin(a+3.9)+0.9*Math.sin(2*a+1.3)
    const foot=smooth(footEdge,footEdge-2.2,y)
    if(lip>0){
      const tone=.95+.05*Math.sin(a+y*.031)
      col=mix(col,PERSIMMON.map(c=>c*tone),lip)
    }
    if(foot>0){
      const tone=.95+.05*Math.sin(2*a+y*.027+1.9)
      col=mix(col,TEAL.map(c=>c*tone),foot)
    }
    const rgb=col.map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
    data.set(rgb,(j*size+i)*4)
    data[(j*size+i)*4+3]=255
  }
  return data
}

function inside(row,size){
  const data=new Uint8ClampedArray(size*size*4)
  for(let j=0;j<size;j++)for(let i=0;i<size;i++){
    const u=(i+.5)/size,v=1-(j+.5)/size
    const a=u*Math.PI*2,y=v*HEIGHT*1000
    const stroke=.5+.5*Math.sin(a+y*.029+1.5*Math.sin(y*.017))
    const patch=.5+.5*Math.sin(2*a-y*.019+1.2)
    let col=CREAM.map(c=>c*(1+(stroke-.5)*.06+(patch-.5)*.05))
    const rgb=col.map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
    data.set(rgb,(j*size+i)*4)
    data[(j*size+i)*4+3]=255
  }
  return data
}

// the beak: one tapered hollow tube in the 45° radial plane, root tangent
// nearly horizontal so the root rim seats inside the 4 mm wall. mm sheet
// dimensions converted to the row's metres; heights are above the base.
const SPOUT=[[44,35],[51.34,36.26],[57.85,39.9],[62.76,45.51],[65.52,52.43],[68,65]].map(([x,h])=>[x/1000,BASEY+h/1000])
const SPOT=Math.PI/4
export default {
  route:'box-teapot', order:140, flowers:false,
  attach:[{shard:1, tube:{path:SPOUT, angle:SPOT, radius:[.011,.006], wall:.0016},
    colour:{x:Math.sin(SPOT)*.048, y:BASEY+.040, z:Math.cos(SPOT)*.048}}],
  paint:{
    size:1024, inside, outside, wrap:true,
    projection:({x,y,z})=>{
      let u=Math.atan2(x,z)/(Math.PI*2)+.5 // texture seam on the back
      u=u-Math.floor(u)
      return [u,Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))]
    }
  },
  row:{
    label:'Box teapot', noun:'teapot', strips:4, width:18, length:22, baseCut:.1, baseY:-.031,
    stops:[[0,0,0],[.1,.02,0],[.23,.034,.006],[.42,.047,.021],[.63,.049,.041],[.84,.042,.054],[1,.037,.062]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.02,waveFreq:6,wavePhase:2},
    slots:[[-.15,.065],[-.15,-.06],[.15,-.06],[.15,.065],[0,.117]],
    angles:[35,-30,45,-40,20],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:1,
    radius:.0019, tolerance:2.5, wall:.004,
    gold:{width:1.2,lip:0,foot:1}
  }
}
