// Plan dimensions are millimetres. One crooked checked corner sits clear of the four gold quarters.
const span=210
const cobalt=[32,70,121]
const ink=[20,45,81]
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
const clamp01=v=>Math.max(0,Math.min(1,v))
function smooth(a,b,x){
  const t=clamp01((x-a)/(b-a))
  return t*t*(3-2*t)
}
function edge(distance,half,soft){
  return 1-smooth(half-soft,half+soft,distance)
}
function oatBase(x,z){
  const grain=.9*Math.sin(x*.31+z*.23)+.55*Math.cos((x-z)*.37)+.25*Math.sin(Math.hypot(x,z)*.71)
  return [243+grain,222+grain*.75,181+grain*.55]
}
function lineAmount(along,cross,centre,width,phase,crook){
  // One pulled brush curve. The broad vertical stroke carries the deliberate crooked check.
  const curve=crook*Math.sin((along-28)*.052+phase)+.35*Math.sin((along-40)*.19+phase*.7)
  const half=width/2*(1+.055*Math.sin(along*.23+phase)+.025*Math.sin(along*.61-phase))
  const body=edge(Math.abs(cross-centre-curve),half,.28)
  if(body<=0)return 0
  const endFade=smooth(28,36,along)*(1-smooth(93,99,along))
  const bristle=.88+.08*Math.sin(cross*2.7+along*.31+phase)+.04*Math.sin(cross*1.4-along*.53)
  return clamp01(body*endFade*bristle)
}
function checkedCorner(x,z){
  const h10=lineAmount(x,z,76,10,.4,0)
  const h4=lineAmount(x,z,87.5,4,1.9,0)
  const v10=lineAmount(z,x,76,10,2.6,2.1)
  const v4=lineAmount(z,x,87.5,4,.9,.55)
  const horizontal=clamp01(h10+h4*(1-h10))
  const vertical=clamp01(v10+v4*(1-v10))
  const amount=clamp01(Math.max(horizontal,vertical)+Math.min(horizontal,vertical)*.35)
  const pool=clamp01(horizontal*vertical*1.5)
  return {amount,pool}
}
function goldBlank(x,z){
  const r=Math.hypot(x,z)
  const a=Math.atan2(x,z)
  let seam=0
  for(let k=0;k<4;k++){
    const target=k*Math.PI/2
    const angular=Math.abs(Math.atan2(Math.sin(a-target),Math.cos(a-target)))
    seam=Math.max(seam,1-smooth(1.25,1.85,angular*r))
  }
  seam*=smooth(20,23,r)
  const footJoin=1-smooth(1.2,1.8,Math.abs(r-22))
  return clamp01(Math.max(seam,footJoin))
}
function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      let rgb=oatBase(x,z)
      const shade=inside?.025:.07
      rgb=mix(rgb,[229,205,164],shade*smooth(58,96,Math.hypot(x,z)))
      if(inside){
        const check=checkedCorner(x,z)
        const amount=check.amount*(1-goldBlank(x,z))
        if(amount>0){
          const blue=mix(cobalt,ink,check.pool)
          const tonal=.045*Math.sin(x*.53+z*.29)+.025*Math.sin((x-z)*.83)
          rgb=mix(rgb,blue.map(c=>c*(1+tonal)),amount*.95)
        }
      }else{
        // Only a quiet echo of the checked corner passes over the square rim.
        const check=checkedCorner(x,z)
        rgb=mix(rgb,cobalt,check.amount*.16*(1-goldBlank(x,z))*smooth(64,88,Math.max(Math.abs(x),Math.abs(z))))
      }
      const o=(j*size+i)*4
      data[o]=Math.max(0,Math.min(255,Math.round(rgb[0])))
      data[o+1]=Math.max(0,Math.min(255,Math.round(rgb[1])))
      data[o+2]=Math.max(0,Math.min(255,Math.round(rgb[2])))
      data[o+3]=255
    }
    return data
  }
}

export default {
  route:'lunch-tray', order:90, flowers:false,
  paint:{
    size:1024, inside:paintFace(true), outside:paintFace(false),
    projection:({x,z})=>[.5+x*1000/span,.5+z*1000/span]
  },
  row:{
    label:'Lunch tray', noun:'tray', hand:'Turn the tray to seat its square corners, then close the breaks around the gold.', level:1, pattern:5, patternSeed:0,
    width:18, length:18, baseCut:.1, wall:.0032, baseY:-.028,
    stops:[[0,0,0],[.1,.022,0],[.4,.059,.001],[.69,.097,.003],[.83,.114,.006],[.94,.127,.016],[1,.132,.022]],
    fracture:{}, strips:4,
    cuts:{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3},
    slots:[[-.15,.065],[-.15,-.06],[.15,-.06],[.15,.065],[0,.117]],
    angles:[35,-30,45,-40,20], facets:4, facetRot:.785398, facetStart:.1, facetAmp:1,
    radius:.0027, tolerance:4, ovalX:1, ovalZ:1,
    gold:{width:1.2,lip:0,foot:1}
  }
}
