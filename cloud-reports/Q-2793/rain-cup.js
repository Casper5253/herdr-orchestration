import * as T from 'three'
import {tallVase,PIECE_ROWS} from './vase.js'

// Bo's rain cup — round 2. Shape preserved from the accepted sheet
// (76 mm mouth x 95 mm yunomi, broad heel, parallel walls); rim now
// fluteless with 96 segments round. Paint is its own function of
// angle, height and side — never the flat x/z saucer map.
const SHEET={
  label:'Rain cup', noun:'cup', width:16, length:24,
  baseCut:.1, baseY:-.047,
  stops:[[0,0,0],[.1,.024,0],[.15,.027,.001],[.21,.032,.006],[.3,.034,.016],[.7,.036,.061],[.95,.0365,.089],[1,.038,.094]],
  smoothShading:true, fracture:{},
  radius:.0027, tolerance:4,
  gold:{width:1.15, lip:0, foot:1}
}
const RAIN_CUP_ROW={...PIECE_ROWS.vase, ...SHEET}
delete RAIN_CUP_ROW.flutes

const HEIGHT=.094, BASEY=-.047
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const MIST=hex('#C4D8D5'),STORM=hex('#365D73'),CREAM=hex('#F2E8C9'),TEA=hex('#F3EBD9'),CLAY=hex('#c49a6e')
const mix=(a,b,t)=>[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t,a[2]+(b[2]-a[2])*t]
const ss=(a,b,t)=>{const k=Math.max(0,Math.min(1,(t-a)/(b-a)));return k*k*(3-2*k)}
// small deterministic noise for brush marks — colour differences, never flat fills
const noise=(x,y)=>{const s=Math.sin(x*127.1+y*311.7)*43758.5453;return s-Math.floor(s)}
const brush=(a,h)=>.94+.05*Math.sin(a*13.7+h*31.4)+.04*Math.sin(a*29.3-h*17.9+1.3)+.03*Math.sin(h*61.2+a*7.7+2.1)+.04*(noise(a*3.3,h*2.9)-.5)

// Cream rain runs: [angleDeg, lengthFrac, halfWidthMm, phase] — three long, one short,
// wandering 1-2 mm like water on a window, each ending in a small bead.
// Angles keep clear of the dry patch centred at 45 deg in the front.
const RUNS=[[2,.60,2.0,0],[95,.66,2.0,2.1],[168,.56,1.7,4.2],[130,.32,1.3,1.3]]
const DRY={angle:45*Math.PI/180,height:1/3,halfA:.25,halfH:.137}
const WALL_R=.036

export function rainPaint(angle,height,side){
  const a=angle,h=Math.max(0,Math.min(1,height))
  if(side==='inside'){
    // tea white all over, soft blue pool at the bottom of the floor
    let col=TEA.slice()
    const pool=ss(.22,.02,h)*.7
    col=mix(col,mix(TEA,STORM,.45),pool)
    return col.map(c=>c*.97+.03*noise(a*13,h*17))
  }
  // outside: warm bare clay at the foot ring and in the dry patch
  if(h<.042+.012*noise(Math.round(a*40),3))return CLAY.map(c=>c*brush(a,h))
  const dth=Math.atan2(Math.sin(a-DRY.angle),Math.cos(a-DRY.angle))
  const oval=(dth/DRY.halfA)**2+((h-DRY.height)/DRY.halfH)**2
  if(oval<1)return CLAY.map(c=>c*brush(a,h))
  // mist ground with brush marks
  let col=MIST.map(c=>c*brush(a,h))
  // storm blue pooling down from the rim, uneven edge, darkest at the rim, gone at two thirds
  const edge=.66+.05*Math.sin(a*3+1.7)+.025*Math.sin(a*7+.4)
  const poolAmt=ss(edge-.13,edge,h)*(.55+.45*ss(.8,1,h))
  col=mix(col,STORM,poolAmt)
  // soft clay halo around the dry patch, and no streak may cross it
  if(oval<1.2)col=mix(CLAY,col,ss(1,1.2,oval))
  // cream rain runs over the pooling
  for(const [deg,len,halfW,phase] of RUNS){
    const a0=deg*Math.PI/180
    // runs start at the rim and run down len fraction of the height
    const t=(1-h)/len              // 0 at rim, 1 at the bead
    if(t<0||t>1.15)continue
    const wander=a0+(.0016/WALL_R)*Math.sin(h*23+phase)+(.0009/WALL_R)*Math.sin(h*51+phase*2)
    const da=Math.atan2(Math.sin(a-wander),Math.cos(a-wander))
    const halfRad=(halfW/1000)/WALL_R
    if(oval<1.2)continue
    const bodyW=halfRad*(1-.3*Math.min(1,t))
    const body=(1-ss(bodyW*.55,bodyW*1.25,Math.abs(da)))*ss(-.02,.06,t)*(1-ss(.96,1.1,t))
    // small bead at the lower end
    const bead=Math.exp(-((t-1)**2)/.004)* (1-ss(halfRad*1.5,halfRad*2.6,Math.abs(da)))
    const amt=Math.min(1,body+bead*1.1)
    if(amt>0)col=mix(col,CREAM,Math.min(1,amt*1.15))
  }
  return col
}

function applyPaint(bowl,row){
  for(const mesh of bowl.children){
    const g=mesh.geometry
    const pos=g.attributes.position,nor=g.attributes.normal
    const colors=new Float32Array(pos.count*3)
    const glazeCount=g.groups[0].count
    for(let i=0;i<pos.count;i++){
      const x=pos.getX(i)+mesh.position.x,y=pos.getY(i)+mesh.position.y,z=pos.getZ(i)+mesh.position.z
      const a=Math.atan2(x,z)
      const h=(y-BASEY)/HEIGHT
      let col
      if(i<glazeCount){
        const nx=nor.getX(i),ny=nor.getY(i),nz=nor.getZ(i)
        const rl=Math.hypot(x,z)||1
        const radial=(nx*x/rl+nz*z/rl)
        const side=(radial<-.12||ny>.3)?'inside':'outside'
        col=rainPaint(a,h,side)
      }else{
        col=CLAY.map(c=>c*.96+.06*noise(a*31,h*47))
      }
      colors[i*3]=col[0];colors[i*3+1]=col[1];colors[i*3+2]=col[2]
    }
    g.setAttribute('color',new T.Float32BufferAttribute(colors,3))
  }
}

export function rainCup({Glaze,Clay}={}){
  const made=tallVase({Glaze,Clay,row:RAIN_CUP_ROW})
  applyPaint(made.bowl,RAIN_CUP_ROW)
  return made
}
export {RAIN_CUP_ROW}
