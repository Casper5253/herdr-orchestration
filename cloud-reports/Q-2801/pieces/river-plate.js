// Millimetres in plan. A long six-lobed oval plate: indigo banks fading to
// celadon, a chalk river bending from left rear to right front, and one
// broad charcoal gull over the far bank, clear of the joins.
// Round 2: every noise term is slower than one wave per 8 texels at size
// 1024 (texel .234 mm, so no spatial frequency above ~.53 rad/mm), the
// river edge is a calm brush line and the gull is a bird from above.
const span=240
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16))
const INDIGO=hex('#254964'),CELADON=hex('#86B9AD'),CHALK=hex('#F8F1DB'),GULL=[52,54,58]

// River centre line: three slow bends from left rear to right front.
function riverCenter(x){
  const t=(x+105)/210
  return -44+88*t+11*Math.sin(Math.PI*t*1.2+.5)+6*Math.sin(Math.PI*t*2.1+1.3)
}

function river(x,z){
  // Calm brush edge: width breathes slowly, transition is a soft 1 mm,
  // and one or two dry-brush breaks thin the chalk where the brush lifted.
  const mid=riverCenter(x)
  const wander=1.5*Math.sin(x*.11+.8)+.8*Math.sin(x*.21+2.9)
  const half=12+1.2*Math.sin(x*.09+2.2)+.8*Math.sin(x*.19+.6)
  const d=Math.abs(z-mid+wander)
  let edge=smooth(half+.5,half-.5,d)
  // dry-brush breaks: two slow patches where the chalk thins to a streak
  const dry1=smooth(.35,.75,Math.sin(x*.043+.7))*smooth(half-2,half-6,d)
  const dry2=smooth(.55,.9,Math.sin(x*.031+3.6))*smooth(half-1,half-5,d)
  edge*=1-.45*Math.max(dry1,dry2)
  return edge
}

function banks(x,z){
  // Indigo at the outer lip, fading to celadon toward the river side.
  const r=Math.hypot(x/1.13,z/.82)
  const depth=smooth(58,96,r)
  let col=mix(CELADON,INDIGO,.25+.75*depth)
  // Brush marks: long slow strokes following the bank flow, all under the
  // frequency cap so nothing beats against the sampling grid.
  const stroke=.5+.5*Math.sin(x*.42+z*.15+1.7*Math.sin(z*.05))
  const stroke2=.5+.5*Math.sin(z*.38-x*.09+2.4)
  const lift=(stroke*.10+stroke2*.06-.08)*(.5+depth)
  col=col.map(c=>c*(1+lift)+4*lift)
  // Small colour differences: broad cooler and warmer patches.
  const patch=.5+.5*Math.sin(x*.13-z*.18+1.2)
  col=mix(col,mix(col,CELADON,.35),patch*.28*(1-depth*.5))
  return col
}

// distance to a tapering brush segment from a to b, width wa at a to wb at b
function strokeSeg(x,z,ax,az,bx,bz,wa,wb){
  const dx=bx-ax,dz=bz-az,len2=dx*dx+dz*dz
  let t=((x-ax)*dx+(z-az)*dz)/len2
  t=Math.max(0,Math.min(1,t))
  const px=ax+dx*t,pz=az+dz*t
  const d=Math.hypot(x-px,z-pz)
  const w=wa+(wb-wa)*t
  return {d,w,t,end:Math.hypot(x-bx,z-bz)}
}

function gull(x,z){
  // From above and behind: small body at the centre, short tail behind,
  // two long wings with a clear elbow — arm reaching forward-out, forearm
  // sweeping back to a tapering tip. ~54 mm tip to tip at (-26,-44).
  const gx=x+26,gz=z+44
  if(Math.abs(gx)>32||Math.abs(gz)>22)return 0
  let a=0
  for(const s of [1,-1]){
    // arm: from shoulder out and slightly forward (rear is -z, bird faces -z)
    const arm=strokeSeg(x,z,-26+s*1.5,-44+1,-26+s*11,-44-6,5.2,3.8)
    a=Math.max(a,smooth(arm.w,arm.w-.8,arm.d))
    // forearm: from the elbow sweeping back and out to the pointed tip
    const fore=strokeSeg(x,z,-26+s*11,-44-6,-26+s*25,-44+8,3.8,.4)
    a=Math.max(a,smooth(fore.w,fore.w-.9,fore.d))
  }
  // body: small oval, tail: short fan behind
  const body=smooth(4.4,2.6,Math.hypot(gx/1.6,(gz-1)/1.15)*2.8)
  const tail=strokeSeg(x,z,-26,-44+3.5,-26,-44+9,2.2,3.0)
  const tailA=smooth(tail.w,tail.w-.8,tail.d)*smooth(4,7,Math.abs(gz-6))
  a=Math.max(a,body,tailA*.85)
  // brush texture: slow bristle variation only
  const bristle=.06*Math.sin(x*.35+z*.21)+.04*Math.sin(z*.28-x*.17)
  return Math.max(0,Math.min(1,a+bristle*a))
}

function plate(x,z,inside){
  const r=Math.hypot(x/1.13,z/.82)
  const grain=1.4*Math.sin(x*.31+z*.19)+1.0*Math.cos(r*.47+x*.07)
  let col=banks(x,z).map(c=>c+grain)
  const ch=river(x,z)
  if(ch>0){
    const wash=.96+.04*Math.sin(x*.38+z*.22)+.03*Math.sin(z*.41)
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
    size:1024, inside:face, outside:face,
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
