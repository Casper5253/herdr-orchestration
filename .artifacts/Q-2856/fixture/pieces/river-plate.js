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
  const dry1=smooth(-.2,1,Math.sin(x*.043+.7))*smooth(half-1,half-9,d)
  const dry2=smooth(0,1,Math.sin(x*.031+3.6))*smooth(half-1,half-9,d)
  edge*=1-.2*Math.max(dry1,dry2)
  return edge
}

function banks(x,z){
  // Indigo at the outer lip, fading to celadon toward the river side.
  const r=Math.hypot(x/1.13,z/.82)
  const depth=smooth(58,96,r)
  let col=mix(CELADON,INDIGO,.25+.75*depth)
  // Brush marks: long slow strokes following the bank flow, all under the
  // frequency cap so nothing beats against the sampling grid.
  const flow=z-riverCenter(x)
  const stroke=.5+.5*Math.sin(flow*.17+1.9*Math.sin(x*.031+.4)+1.1*Math.sin(x*.053+z*.047))
  const lift=(stroke-.5)*.09*(.5+depth)
  col=col.map(c=>c*(1+lift)+4*lift)
  // Small colour differences: broad cooler and warmer patches.
  const patch=.5+.5*Math.sin(x*.13-z*.18+1.2)
  col=mix(col,mix(col,CELADON,.35),patch*.28*(1-depth*.5))
  return col
}

function gull(x,z){
  // Seen from above: one brush line per wing, lifted at the elbow and swept
  // back to a fine tip. About 54 mm across, inside one shard.
  const gx=x+26,gz=z+44,u=Math.abs(gx)/27
  if(u>1||Math.abs(gz)>20)return 0
  const line=-9.5*Math.sin(Math.PI*Math.pow(u,.8))*(1-.35*u)+9*u*u
  const half=.25+2.5*Math.pow(1-u,.75)*(.55+.45*Math.sin(Math.PI*Math.min(1,u*1.6)))
  const wing=smooth(half+.35,half-.35,Math.abs(gz-line))
  const along=(gz-1.5)/8.5
  const width=2.5*Math.sqrt(Math.max(0,1-along*along))
  const body=smooth(width+.35,width-.35,Math.abs(gx))*(Math.abs(along)<1?1:0)
  return Math.max(wing,body)
}

function plate(x,z,inside){
  const r=Math.hypot(x/1.13,z/.82)
  const grain=1.2*Math.sin(x*.09+1.7*Math.sin(z*.06))
  let col=banks(x,z).map(c=>c+grain)
  const ch=river(x,z)
  if(ch>0){
    const wash=.97+.03*Math.sin(x*.07+1.4*Math.sin(z*.05))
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
    label:'River plate', noun:'plate', smoothShading:true, strips:6, width:14, length:18, baseCut:.1, wall:.0032, baseY:-.027,
    stops:[[0,0,0],[.1,.02,0],[.4,.058,.001],[.65,.078,.004],[.82,.089,.012],[1,.097,.019]],
    rimWave:{freq:6,ampR:.047,ampY:.002,start:.65},
    cuts:{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3},
    slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
    angles:[35,-45,25,-30,40,-20,50], radius:.0027, tolerance:4, ovalX:1.13, ovalZ:.82,
    gold:{width:1.35,lip:0,foot:1},
    fracture:{}
  }
}
