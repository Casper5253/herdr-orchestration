// Millimetres in plan. A long six-lobed oval plate: indigo banks fading to
// celadon, a chalk river bending from left rear to right front, and one
// broad charcoal gull over the far bank, clear of the joins.
const span=240
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16))
const INDIGO=hex('#254964'),CELADON=hex('#86B9AD'),CHALK=hex('#F8F1DB'),GULL=[52,54,58]

// River centre line: bends from left rear (x<0,z<0) to right front.
function riverCenter(x){
  const t=(x+105)/210
  return -46+92*t+13*Math.sin(Math.PI*t*1.35+.4)-7*Math.sin(Math.PI*t*2.6)
}

function river(x,z,grain){
  // Soft chalk channel, 24 mm wide, edges uneven like a brush pulled in one pass.
  const mid=riverCenter(x)
  const wander=1.6*Math.sin(x*.23+1.1)+.9*Math.sin(x*.61)
  const half=12+1.3*Math.sin(x*.17+2.2)+.7*Math.sin(x*.43)
  const d=Math.abs(z-mid+wander)
  return smooth(half+1.6,half-2.2,d)
}

function banks(x,z,inside){
  // Indigo at the outer lip, fading to celadon toward the river side.
  const r=Math.hypot(x/1.13,z/.82)
  const depth=smooth(58,96,r)
  let col=mix(CELADON,INDIGO,.25+.75*depth)
  // Brush marks: long strokes following the flow of the banks.
  const stroke=.5+.5*Math.sin(x*.9+z*.32+1.7*Math.sin(z*.11))
  const stroke2=.5+.5*Math.sin(z*1.7-x*.21+2.4)
  const lift=(stroke*.10+stroke2*.06-.08)*(0.5+depth)
  col=col.map(c=>c*(1+lift)+4*lift)
  // Small colour differences: cooler and warmer patches.
  const patch=.5+.5*Math.sin(x*.31-z*.43+1.2)
  col=mix(col,mix(col,CELADON,.35),patch*.28*(1-depth*.5))
  return col
}

function gull(x,z){
  // One broad charcoal gull in flight over the far bank, centred (-30,-36),
  // wings sweep ~38 mm tip to tip in a shallow arc, thinning toward the tips.
  const lx=(x+26)/27,lz=(z+44)/27
  if(Math.abs(lx)>1.4||Math.abs(lz)>1.2)return 0
  // shallow wide arc: wings rise toward the tips
  const arc=-.30*lx*lx+.10
  const taper=1-Math.min(1,Math.abs(lx))**.85
  const w=.10+.22*taper*taper
  const dy=lz-arc
  const along=smooth(1.25,.95,Math.abs(lx))
  const wing=smooth(w,w*.3,Math.abs(dy))*along
  // small body under the centre of the arc
  const body=smooth(.40,.16,Math.hypot(lx/.32,(lz+.02)/.26))
  const bristle=.05*Math.sin(x*2.3+z*1.1)+.04*Math.sin(z*3.1-x*1.7)
  const a=Math.max(wing,body)
  return Math.max(0,Math.min(1,a+bristle*a))
}

function plate(x,z,inside){
  const r=Math.hypot(x/1.13,z/.82)
  const grain=1.5*Math.sin(x*.43+z*.27)+1.1*Math.cos(r*1.9+x*.13)
  let col=banks(x,z,inside).map(c=>c+grain)
  const ch=river(x,z,grain)
  if(ch>0){
    // chalk reserved channel with its own pale brush texture
    const wash=.96+.05*Math.sin(x*.7+z*.3)+.03*Math.sin(z*1.3)
    col=mix(col,CHALK.map(c=>c*wash+grain*.4),ch)
  }
  const g=gull(x,z)*(1-ch) // the gull never crosses into the river
  if(g>0)col=mix(col,GULL,g*.92)
  return col
}

function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      const rgb=plate(x,z,inside)
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

const face=paintFace(true)

export default {
  route:'river-plate', order:60, flowers:false,
  paint:{
    size:512, inside:face, outside:face,
    projection:({x,z})=>[.5+x*1000/span,.5+z*1000/span]
  },
  row:{
    label:'River plate', noun:'plate', smoothShading:true, strips:6, width:14, length:18, baseCut:.1, baseY:-.027,
    stops:[[0,0,0],[.1,.02,0],[.4,.058,.001],[.65,.078,.004],[.82,.089,.012],[1,.097,.019]],
    rimWave:{freq:6,ampR:.047,ampY:.002,start:.65},
    cuts:{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3},
    slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
    angles:[35,-45,25,-30,40,-20,50], radius:.0027, tolerance:4, ovalX:1.13, ovalZ:.82,
    gold:{width:1.35,lip:0,foot:1},
    fracture:{}
  }
}
