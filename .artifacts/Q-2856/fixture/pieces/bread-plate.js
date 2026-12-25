// Millimetres in plan. Two straight cobalt bands cross the long z crack ahead of the foot.
const span=210
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
const clamp01=v=>Math.max(0,Math.min(1,v))
function smooth(a,b,x){
  const t=clamp01((x-a)/(b-a))
  return t*t*(3-2*t)
}
function strokeEdge(distance,half,soft){
  return 1-smooth(half-soft,half+soft,distance)
}
function band(x,z,centre,width,dryEnd){
  // A hand-pulled straight stroke: its centre wanders slightly, its edges are not parallel,
  // and bristle direction follows the horizontal pull rather than filling a flat rectangle.
  const wander=.22*Math.sin(x*.113+centre*.71)+.11*Math.sin(x*.397+centre*.19)
  const upper=.18*Math.sin(x*.271+centre)+.08*Math.sin(x*.923-centre)
  const lower=.16*Math.sin(x*.331-centre*.4)+.07*Math.cos(x*.811+centre)
  const half=width/2+(z>centre?upper:lower)
  const amount=strokeEdge(Math.abs(z-centre-wander),half,.34)
  if(amount<=0)return 0
  const chord=Math.sqrt(Math.max(0,100*100-centre*centre))
  const bristle=.05*Math.sin(z*7.9+x*.23)+.035*Math.sin(z*15.7-x*.11)
  let pull=.94+.035*Math.sin(x*.19+centre)+.018*Math.sin(x*1.31+z*.4)+.075*Math.sin(z*7.9+x*.05)+.035*Math.sin(z*15.7-x*.04)
  if(dryEnd){
    const dry=smooth(chord-34,chord-4,x+bristle*8)
    pull*=1-.68*dry
    pull+=.10*dry*Math.max(0,Math.sin(z*18+x*.42))
  }
  return clamp01(amount*pull)
}
function goldBlank(x,z){
  // Keep pigment out from under the repair: the two z cracks and the whole 50 mm foot join.
  const long=(1-smooth(1.5,2.0,Math.abs(x)))*smooth(24,27,Math.abs(z))
  const footJoin=1-smooth(1.4,2.0,Math.abs(Math.hypot(x,z)-25))
  return clamp01(Math.max(long,footJoin))
}
function rimLine(x,z){
  const r=Math.hypot(x,z)
  const wobble=.20*Math.sin(Math.atan2(z,x)*5.2+.4)+.09*Math.sin(Math.atan2(z,x)*11.7)
  const amount=strokeEdge(Math.abs(r-(93.2+wobble)),.72,.25)
  if(amount<=0)return 0
  return amount*(.76+.16*Math.sin(x*.37-z*.19)+.08*Math.sin((x+z)*1.17))
}
function flourBase(x,z){
  const r=Math.hypot(x,z)
  const grain=1.1*Math.sin(x*.41+z*.27)+.8*Math.cos(r*1.43)+.35*Math.sin((x-z)*2.2)
  return [250+grain,235+grain*.8,209+grain*.65]
}
function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    const cobalt=[32,70,121]
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      let rgb=flourBase(x,z)
      if(inside){
        const broad=band(x,z,36,10,true)
        const fine=band(x,z,49,4,false)
        const rim=rimLine(x,z)
        const blueAmount=clamp01(broad+fine*(1-broad)+rim*(1-Math.max(broad,fine)))*(1-goldBlank(x,z))
        if(blueAmount>0){
          const tonal=.055*Math.sin(x*.53+z*.19)+.035*Math.sin(x*1.7-z*.67)
          const blue=[cobalt[0]*(1+tonal),cobalt[1]*(1+tonal*.7),cobalt[2]*(1+tonal*.45)]
          rgb=mix(rgb,blue,blueAmount*.94)
        }
      }else{
        // The outside stays quiet flour white; the same fine blue is carried over the turned rim.
        const rim=rimLine(x,z)
        if(rim>0)rgb=mix(rgb,cobalt,rim*.72*(1-goldBlank(x,z)))
        const footShade=smooth(27,23,Math.hypot(x,z))*.08
        rgb=mix(rgb,[229,213,181],footShade)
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
  route:'bread-plate', order:80, flowers:false,
  paint:{
    size:512, inside:paintFace(true), outside:paintFace(false),
    projection:({x,z})=>[.5+x*1000/span,.5+z*1000/span]
  },
  row:{
    label:'Bread plate', noun:'plate', hand:'Turn the plate so the long crack crosses the stripes, then close the breaks.', level:1, pattern:2, patternSeed:0,
    strips:2, width:26, length:16, baseCut:.09, wall:.0032, baseY:-.030,
    stops:[[0,0,0],[.09,.025,0],[.46,.06,.001],[.64,.073,.002],[.81,.086,.009],[.91,.094,.012],[1,.1,.013]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.018,waveFreq:5,wavePhase:2},
    slots:[[-.150,.040],[.145,.040],[0,-.105]],
    angles:[-45,40,20], radius:.0027, tolerance:4, ovalX:1, ovalZ:1,
    gold:{width:1.35,lip:0,foot:1},
    fracture:{seed:1101,cracks:3,forks:0,impactR:.48,impactDeg:205,baseDeg:0}
  }
}
