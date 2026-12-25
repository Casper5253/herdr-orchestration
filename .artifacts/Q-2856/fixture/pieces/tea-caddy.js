// Height and crosswise distances are millimetres on the caddy wall; angles are radians.
const TAU=Math.PI*2
const height=77
const tea=[66,44,41]
const iron=[33,31,37]
const persimmon=[187,89,54]
const bone=[243,222,186]
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
const clamp01=v=>Math.max(0,Math.min(1,v))
function smooth(a,b,x){
  const t=clamp01((x-a)/(b-a))
  return t*t*(3-2*t)
}
function angleDelta(a,b){
  return Math.atan2(Math.sin(a-b),Math.cos(a-b))
}
function band(theta,v){
  // One continuous stroke around the shoulder. At the front it sits 9 mm lower than at the back.
  const centre=.805-.058*Math.cos(theta)+.004*Math.sin(2*theta+.35)
  const half=(7/height)/2*(.91+.07*Math.sin(theta+1.1)+.025*Math.sin(3*theta-.4))
  const distance=Math.abs(v-centre)
  const amount=1-smooth(half-.004,half+.004,distance)
  if(amount<=0)return 0
  const pull=.88+.07*Math.sin(theta*4+.8)+.04*Math.sin(theta*7-v*3.1)
  return clamp01(amount*pull)
}
function boneDot(theta,v){
  // One small lid-coloured dot on the front shoulder, irregular rather than machined round.
  const dx=angleDelta(theta,.24)*32*.5
  const dy=(v-.866)*height*1.2
  const wobble=.22*Math.sin(theta*3+v*4)+.12*Math.sin(theta*5-1.2)
  const d=Math.hypot(dx,dy)
  return 1-smooth(1.85+wobble,2.25+wobble,d)
}
function goldBlank(theta,v){
  // Leave the winding stroke interrupted where the six neck-to-base joins carry gold.
  let seam=0
  for(let k=0;k<6;k++){
    const d=Math.abs(angleDelta(theta,k*TAU/6))*32
    seam=Math.max(seam,1-smooth(.85,1.35,d))
  }
  const footJoin=1-smooth(1.0,1.6,Math.abs(v*height-1.5))
  return clamp01(Math.max(seam,footJoin))
}
function glaze(row,size){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      // Painter space follows the projection below: u once round the wall, v bottom to lip.
      const u=(i+.5)/size,v=1-(j+.5)/size
      const theta=(u-.5)*TAU
      const low=.9+.045*Math.sin(theta*2+v*3.5)+.025*Math.sin(theta*5-v*2.2)
      let rgb=mix(iron,tea,smooth(.61,.72,v))
      rgb=rgb.map(c=>c*low)
      const shoulderLight=.055*smooth(.68,.96,v)+.018*Math.sin(theta*3+.4)
      rgb=mix(rgb,[92,61,50],Math.max(0,shoulderLight))
      const bandAmount=band(theta,v)*(1-goldBlank(theta,v))
      if(bandAmount>0){
        const tonal=.045*Math.sin(theta*5+1.7)+.025*Math.sin(theta*2-v*2.4)
        rgb=mix(rgb,persimmon.map(c=>c*(1+tonal)),bandAmount*.94)
      }
      const dot=boneDot(theta,v)*(1-goldBlank(theta,v))
      if(dot>0)rgb=mix(rgb,bone,dot*.9)
      const o=(j*size+i)*4
      data[o]=Math.max(0,Math.min(255,Math.round(rgb[0])))
      data[o+1]=Math.max(0,Math.min(255,Math.round(rgb[1])))
      data[o+2]=Math.max(0,Math.min(255,Math.round(rgb[2])))
      data[o+3]=255
    }
    return data
  }
}
const wallPaint=glaze()

export default {
  route:'tea-caddy', order:110, flowers:false,
  paint:{
    size:1024, inside:wallPaint, outside:wallPaint, wrap:true,
    projection:({x,y,z})=>{
      const theta=Math.atan2(x,z)
      return [(theta+Math.PI)/TAU,(y+.041)/(height/1000)]
    }
  },
  row:{
    label:'Tea caddy', noun:'caddy', hand:'Turn the caddy to follow the winding band, then close the neck-first breaks.', level:3, pattern:6, patternSeed:0,
    strips:6, width:10, length:22, baseCut:.1, wall:.0032, baseY:-.041,
    stops:[[0,0,0],[.1,.021,0],[.22,.033,.007],[.4,.036,.025],[.7,.035,.056],[.84,.031,.065],[.92,.022,.069],[1,.022,.077]],
    fracture:{},
    cuts:{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3},
    slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
    angles:[35,-45,25,-30,40,-20,50], radius:.0023, tolerance:3.2, ovalX:1, ovalZ:1,
    gold:{width:1.2,lip:0,foot:1}
  }
}
