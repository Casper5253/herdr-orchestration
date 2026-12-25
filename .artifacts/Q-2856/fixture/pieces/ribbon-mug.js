// 08 · Ribbon mug. Buttermilk glaze, a raspberry ribbon edged in honey
// carried round the body in two unequal bands, four dark button dots near
// the lower one. One 15 × 4 mm rounded strap loop on shard 2, centred at +x.
// Paint wraps once around the wall; everything periodic in u.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const lin=c=>Math.pow(c,2.2),unlin=c=>Math.pow(c,1/2.2)
const BUTTER=hex('#F9E5BB').map(lin),RASP=hex('#B53B50').map(lin),HONEY=hex('#D78A30').map(lin),BUTTON=[.13,.09,.07].map(lin)

const HEIGHT=.087,BASEY=-.044

function band(y,lo,hi,edge,a){
  // raspberry band with honey edging: honey reaches `edge` mm further each side
  const wander=v=>v
  const rIn=smooth(lo,lo+1.6,y)*smooth(hi,hi-1.6,y)
  const hIn=smooth(lo-edge,lo-edge+1.6,y)*smooth(hi+edge,hi+edge-1.6,y)
  return {rasp:rIn,honey:Math.max(0,hIn-rIn)}
}

function outside(row,size){
  const data=new Uint8ClampedArray(size*size*4)
  for(let j=0;j<size;j++)for(let i=0;i<size;i++){
    const u=(i+.5)/size,v=1-(j+.5)/size
    const a=u*Math.PI*2,y=v*HEIGHT*1000 // angle and height in mm; integer cycles in a keep the wrap continuous
    // buttermilk ground, slow broad brush variation
    const stroke=.5+.5*Math.sin(a+y*.025+1.5*Math.sin(y*.015))
    const patch=.5+.5*Math.sin(2*a-y*.017+1.1)
    let col=BUTTER.map(c=>c*(1+(stroke-.5)*.06+(patch-.5)*.05))
    col=col.map(c=>c*(1-.05*smooth(20,3,y)))
    // two unequal bands: wide upper, narrow lower, edges wandering slowly round the pot
    const wob=1.6*Math.sin(a+.8)+.8*Math.sin(2*a+2.4)
    const upper=band(y,54+wob*.6,66+wob*.5,2.2,a)
    const lower=band(y,25+wob*.4,31+wob*.45,1.8,a)
    for(const b of [upper,lower]){
      if(b.honey>0)col=mix(col,HONEY,Math.min(1,b.honey)*.92)
      if(b.rasp>0){
        const tone=.95+.05*Math.sin(a+y*.027)
        col=mix(col,RASP.map(c=>c*tone),Math.min(1,b.rasp))
      }
    }
    // four dark button dots in a row just below the lower band, centred on the front
    const x=(u-.5)*258 // mm from the front centreline; buttons sit within ±24 mm, far from the wrap
    for(const bx of [-18,-6,6,18]){
      const d=Math.hypot(x-bx,y-20.5)
      const dot=smooth(2.1,1.5,d)
      if(dot>0)col=mix(col,BUTTON,dot)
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
    const stroke=.5+.5*Math.sin(a+y*.025+1.5*Math.sin(y*.015))
    const patch=.5+.5*Math.sin(2*a-y*.017+1.1)
    let col=BUTTER.map(c=>c*(1+(stroke-.5)*.06+(patch-.5)*.05))
    col=col.map(c=>c*(1-.05*smooth(20,3,y)))
    const rgb=col.map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
    data.set(rgb,(j*size+i)*4)
    data[(j*size+i)*4+3]=255
  }
  return data
}

// the strap path in metres: sheet millimetres (x radius, height above base)
const strapPath=[[39,72],[69,73],[76,48],[66,24],[38,20]].map(([x,h])=>[x/1000,BASEY+h/1000])

export default {
  route:'ribbon-mug', order:80, flowers:false,
  attach:[
    {shard:2, strap:{path:strapPath, angle:Math.PI/2, width:.015, thickness:.004},
     colour:{x:.041,y:BASEY+.060,z:0}}
  ],
  paint:{
    size:1024, inside, outside, wrap:true,
    projection:({x,y,z})=>{
      let u=Math.atan2(x,z)/(Math.PI*2)+.5 // texture seam on the back
      u=u-Math.floor(u)
      return [u,Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))]
    }
  },
  row:{
    label:'Ribbon mug', noun:'mug', strips:6, width:10, length:22, baseCut:.1, baseY:-.044,
    stops:[[0,0,0],[.1,.026,0],[.23,.037,.008],[.48,.041,.035],[.82,.041,.073],[1,.042,.087]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.02,waveFreq:6,wavePhase:2},
    slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
    angles:[-50,35,55,-25,40,-45,30],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:1,
    radius:.0019, tolerance:2.5, wall:.004,
    gold:{width:1.2,lip:0,foot:1}
  }
}
