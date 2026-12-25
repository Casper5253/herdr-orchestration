// Bo's rain cup as a piece-kit module. The paint is a function of angle,
// height and side, one image per face: u runs once around the wall and
// v is height.
// Colours match the accepted round-2 vertex-painted cup exactly.
const mix=(a,b,t)=>[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t,a[2]+(b[2]-a[2])*t]
const ss=(a,b,t)=>{const k=Math.max(0,Math.min(1,(t-a)/(b-a)));return k*k*(3-2*k)}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16))
const MIST=hex('#C4D8D5').map(c=>c/255),STORM=hex('#365D73').map(c=>c/255)
const CREAM=hex('#F2E8C9').map(c=>c/255),TEA=hex('#F3EBD9').map(c=>c/255),CLAY=hex('#c49a6e').map(c=>c/255)
const noise=(x,y)=>{const s=Math.sin(x*127.1+y*311.7)*43758.5453;return s-Math.floor(s)}
const brush=(a,h)=>.94+.05*Math.sin(a*13.7+h*31.4)+.04*Math.sin(a*29.3-h*17.9+1.3)+.03*Math.sin(h*61.2+a*7.7+2.1)+.04*(noise(a*3.3,h*2.9)-.5)

const RUNS=[[2,.60,2.0,0],[95,.66,2.0,2.1],[168,.56,1.7,4.2],[130,.32,1.3,1.3]]
const DRY={angle:45*Math.PI/180,height:1/3,halfA:.25,halfH:.137}
const WALL_R=.036

function rainPaint(angle,height,side){
  const a=angle,h=Math.max(0,Math.min(1,height))
  if(side==='inside'){
    let col=TEA.slice()
    const pool=ss(.22,.02,h)*.7
    col=mix(col,mix(TEA,STORM,.45),pool)
    return col.map(c=>c*.97+.03*noise(a*13,h*17))
  }
  if(h<.042+.012*noise(Math.round(a*40),3))return CLAY.map(c=>c*brush(a,h))
  const dth=Math.atan2(Math.sin(a-DRY.angle),Math.cos(a-DRY.angle))
  const oval=(dth/DRY.halfA)**2+((h-DRY.height)/DRY.halfH)**2
  if(oval<1)return CLAY.map(c=>c*brush(a,h))
  let col=MIST.map(c=>c*brush(a,h))
  const edge=.66+.05*Math.sin(a*3+1.7)+.025*Math.sin(a*7+.4)
  const poolAmt=ss(edge-.13,edge,h)*(.55+.45*ss(.8,1,h))
  col=mix(col,STORM,poolAmt)
  if(oval<1.2)col=mix(CLAY,col,ss(1,1.2,oval))
  for(const [deg,len,halfW,phase] of RUNS){
    const a0=deg*Math.PI/180
    const t=(1-h)/len
    if(t<0||t>1.15)continue
    const wander=a0+(.0016/WALL_R)*Math.sin(h*23+phase)+(.0009/WALL_R)*Math.sin(h*51+phase*2)
    const da=Math.atan2(Math.sin(a-wander),Math.cos(a-wander))
    const halfRad=(halfW/1000)/WALL_R
    if(oval<1.2)continue
    const bodyW=halfRad*(1-.3*Math.min(1,t))
    const body=(1-ss(bodyW*.55,bodyW*1.25,Math.abs(da)))*ss(-.02,.06,t)*(1-ss(.96,1.1,t))
    const bead=Math.exp(-((t-1)**2)/.004)*(1-ss(halfRad*1.5,halfRad*2.6,Math.abs(da)))
    const amt=Math.min(1,body+bead*1.1)
    if(amt>0)col=mix(col,CREAM,Math.min(1,amt*1.15))
  }
  return col
}

function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const uf=(i+.5)/size,vf=1-(j+.5)/size // v=1 at top row
      const angle=uf*Math.PI*2
      const rgb=rainPaint(angle,vf,inside?'inside':'outside')
      data.set(rgb.map(c=>Math.max(0,Math.min(255,Math.round(255*Math.pow(Math.max(0,c),1/2.2))))),(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

const HEIGHT=.094,BASEY=-.047

export default {
  route:'rain-cup', order:70, flowers:false,
  paint:{
    size:1024, wrap:true, inside:paintFace(true), outside:paintFace(false),
    projection:({x,y,z})=>{
      const a=Math.atan2(x,z)/(Math.PI*2)
      const af=a<0?a+1:a
      const h=Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))
      return [af,h]
    }
  },
  row:{
    label:'Rain cup', noun:'cup', strips:6, width:16, length:24,
    baseCut:.1, wall:.0032, baseY:-.047,
    stops:[[0,0,0],[.1,.024,0],[.15,.027,.001],[.21,.032,.006],[.3,.034,.016],[.7,.036,.061],[.95,.0365,.089],[1,.038,.094]],
    smoothShading:true, fracture:{},
    cuts:{base:.035,baseFreq:2,basePhase:.3,wave:.025,waveFreq:9,wavePhase:3},
    slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
    angles:[35,-45,25,-30,40,-20,50], ovalX:1, ovalZ:1,
    radius:.0027, tolerance:4,
    gold:{width:1.15,lip:0,foot:1}
  }
}
