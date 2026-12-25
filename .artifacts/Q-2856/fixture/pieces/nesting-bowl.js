// 13 · Outer nesting bowl. Harbour blue outside, mist inside, one cream
// ferry on the rim. Five shards: four quarters and the foot.
// Paint wraps once around the wall; inside and outside are separate faces
// stacked in one image. All variation slower than 8 texels per wave.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const lin=c=>Math.pow(c,2.2),unlin=c=>Math.pow(c,1/2.2)
const HARBOUR=hex('#365D73').map(lin),MIST=hex('#C4D8D5').map(lin),CREAM=hex('#FFF1D1').map(lin)

const HEIGHT=.069,BASEY=-.035
const CIR=433 // rim circumference in mm, design space runs once around

// one curved tapering brush stroke in millimetres
function strokeMm(x,y,x0,y0,xm,ym,x1,y1,wmax,profile){
  let bestT=0,bestD=1e9
  for(let pass=0;pass<2;pass++){
    const n=pass?8:40,span=pass?1/20:1,base=pass?bestT-1/40:0
    for(let k=0;k<=n;k++){
      const t=Math.max(0,Math.min(1,base+span*k/n)),s=1-t
      const px=s*s*x0+2*s*t*xm+t*t*x1,py=s*s*y0+2*s*t*ym+t*t*y1
      const d=(x-px)*(x-px)+(y-py)*(y-py)
      if(d<bestD){bestD=d;bestT=t}
    }
  }
  const w=wmax*profile(bestT)
  return {d:Math.sqrt(bestD),w,t:bestT}
}
const swell=t=>t<.55?.25+.75*(t/.55):Math.max(.05,(1-t)/.45)

// the cream ferry: hull one swept stroke, raised ends, cabin one short
// stroke, thin funnel — every part a single curve
function ferry(x,y,cx,cy,sc,flip){
  let a=0
  const f=flip?-1:1
  // hull: long shallow curve, tapering to lifted bow and stern
  const hull=strokeMm(x,y,cx-11*sc*f,cy+1.5*sc,cx,cy-2.2*sc,cx+11*sc*f,cy+1.5*sc,3.2*sc,swell)
  a=Math.max(a,smooth(hull.w,hull.w*.55,hull.d))
  // cabin: short low stroke amidships
  const cabin=strokeMm(x,y,cx-3.5*sc*f,cy+2.6*sc,cx,cy+3.2*sc,cx+3.5*sc*f,cy+2.6*sc,2*sc,t=>.95-.45*Math.abs(t-.5))
  a=Math.max(a,smooth(cabin.w,cabin.w*.55,cabin.d))
  // funnel: one thin stroke rising aft of the cabin
  const funnel=strokeMm(x,y,cx-1.5*sc*f,cy+4*sc,cx-1.9*sc*f,cy+5.6*sc,cx-2.3*sc*f,cy+7*sc,1.1*sc,t=>1-.45*t)
  a=Math.max(a,smooth(funnel.w,funnel.w*.55,funnel.d))
  return a
}

function outside(row,size){
  const data=new Uint8ClampedArray(size*size*4)
  for(let j=0;j<size;j++)for(let i=0;i<size;i++){
    const u=(i+.5)/size,v=1-(j+.5)/size
    const x=u*CIR,y=v*HEIGHT*1000
    // harbour blue ground, slow broad brush variation
    const stroke=.5+.5*Math.sin(x*.017+y*.031+1.5*Math.sin(y*.019))
    const patch=.5+.5*Math.sin(x*.011-y*.021+1.3)
    let col=HARBOUR.map(c=>c*(1+(stroke-.5)*.09+(patch-.5)*.07))
    // deepens toward the foot, lightens a touch at the rim
    col=col.map(c=>c*(1-.10*smooth(26,4,y)+.06*smooth(56,66,y)))
    // the cream ferry steaming along the rim, bow to the right
    const fy=57,fx=216
    const fr=ferry(x,y,fx,fy,1.15,false)
    if(fr>0)col=mix(col,CREAM,fr)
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
    const x=u*CIR,y=v*HEIGHT*1000
    // mist inside, calm: faint slow variation, pooling softer and deeper low in the bowl
    const stroke=.5+.5*Math.sin(x*.013+y*.027+1.4*Math.sin(x*.009))
    let col=MIST.map(c=>c*(1+(stroke-.5)*.05))
    col=col.map(c=>c*(1-.07*smooth(30,4,y)))
    const rgb=col.map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
    data.set(rgb,(j*size+i)*4)
    data[(j*size+i)*4+3]=255
  }
  return data
}

export default {
  route:'nesting-bowl', order:130, flowers:false,
  paint:{
    size:1024, inside, outside, wrap:true,
    projection:({x,y,z})=>{
      let u=Math.atan2(x,z)/(Math.PI*2)+.5 // texture seam on the back
      u=u-Math.floor(u)
      return [u,Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))]
    }
  },
  row:{
    label:'Outer bowl', noun:'bowl', strips:4, width:18, length:22, baseCut:.1, baseY:-.035,
    stops:[[0,0,0],[.1,.022,0],[.24,.033,.007],[.5,.049,.025],[.8,.063,.05],[1,.069,.069]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.02,waveFreq:6,wavePhase:2},
    slots:[[-.15,.065],[-.15,-.06],[.15,-.06],[.15,.065],[0,.117]],
    angles:[35,-30,45,-40,20],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:1,
    radius:.0019, tolerance:2.5, wall:.004,
    gold:{width:1.2,lip:0,foot:1}
  }
}
