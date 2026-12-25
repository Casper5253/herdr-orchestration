// 10 · Moon flask. Midnight porcelain, a full parchment moon high on the
// broad face, one smoky cloud across its lower third, a slim crescent on
// the reverse. Paint wraps once around the wall: u is angle, v is height.
// Every noise term is slower than one wave per 8 texels at size 1024.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const MIDNIGHT=hex('#192C4B'),PARCHMENT=hex('#F0DBA8'),SMOKE=hex('#6E8CA8')
const lin=c=>Math.pow(c,2.2) // mix in linear light like the glaze does
const unlin=c=>Math.pow(c,1/2.2)
const MIDL=MIDNIGHT.map(lin),PARL=PARCHMENT.map(lin),SMOL=SMOKE.map(lin)

const HEIGHT=.099,BASEY=-.056
// u layout: angle/(2π) shifted so the seam falls on the narrow side edge.
// +z broad face sits at u .25, reverse at u .75.

// The moon: a 55 mm disc high on the broad face. Belly circumference makes
// 55 mm of arc about .2 of u at the belly; vertical share .555 of height.
const MOON={u:.25,v:.52,ru:.145,rv:.24}

function moonHalo(u,v){
  // distance in the unwrapped plane, compensating the u/v aspect
  const du=(u-MOON.u),dv=(v-MOON.v)
  const ru=MOON.ru*(1+Math.max(0,v-MOON.v)*1.2+Math.max(0,MOON.v-v)*.3)
  const d=Math.hypot(du/ru,dv/MOON.rv)
  return d
}

function cloud(u,v){
  // one smoky blue pass across the moon's lower third: a slow curved band,
  // thick in the middle of the stroke and tapering at both ends
  if(Math.abs(u-MOON.u)>.16)return 0
  const t=(u-(MOON.u-.16))/.32 // 0..1 along the stroke
  if(t<0||t>1)return 0
  const midV=MOON.v-.12*MOON.rv/ .27*.27 - .14+.05*Math.sin(Math.PI*t*1.3) // lower third, gently rising
  const mid=MOON.v-.13+.045*Math.sin(Math.PI*t*1.35+.3)
  const half=(.038+.028*Math.sin(Math.PI*t)) // tapering width
  const d=Math.abs(v-mid)
  const body=smooth(half,half*.35,d)
  // dry brush: the trailing edge thins into streaks
  const wisp=.5+.5*Math.sin(u*39.0+2.2) // slow: .039 rad/texel-unit — checked below
  return body*(.55+.45*smooth(.2,.8,t))* (0.75+.25*wisp)
}

function crescent(u,v){
  // slim crescent on the reverse face: a disc with a shadow disc offset
  const du=u-.75,dv=v-.55
  const d=Math.hypot(du/.045,dv/.14)
  if(d>1.3)return 0
  const disc=smooth(1,.88,d)
  const bite=smooth(.95,.75,Math.hypot((du-.018)/.045,(dv+.01)/.14))
  return Math.max(0,disc-bite*.96)
}

function flask(u,v){
  // midnight ground with slow broad brush variation
  const stroke=.5+.5*Math.sin(u*6.3+v*4.1+1.9*Math.sin(v*2.2))
  const patch=.5+.5*Math.sin(u*3.1-v*2.7+.8)
  let col=MIDL.map(c=>c*(1+(stroke-.5)*.10+(patch-.5)*.08))
  // horizon-shelf shading: slightly deeper towards the foot
  col=col.map(c=>c*(1-.12*smooth(.25,.02,v)))
  // the moon with a hand-painted edge and slight tonal unevenness
  const d=moonHalo(u,v)
  if(d<1.15){
    const edge=smooth(1,.93,d)
    if(edge>0){
      const tone=.94+.06*Math.sin(u*5.1+1.1)+.04*Math.sin(v*3.7+u*2.3)
      col=mix(col,PARL.map(c=>c*tone),edge)
    }
  }
  const cl=cloud(u,v)
  if(cl>0)col=mix(col,SMOL,cl*.8)
  const cr=crescent(u,v)
  if(cr>0)col=mix(col,PARL.map(c=>c*.97),cr*.9)
  return col
}

function paintFace(){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const u=(i+.5)/size,v=1-(j+.5)/size
      const rgb=flask(u,v).map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

const face=paintFace()

export default {
  route:'moon-flask', order:100, flowers:false,
  paint:{
    size:1024, inside:face, outside:face, wrap:true,
    projection:({x,y,z})=>{
      const a=Math.atan2(x,z)/(Math.PI*2)
      let u=a+.25 // seam at the narrow side edge (x+), not on either face
      u=u-Math.floor(u)
      const h=Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))
      return [u,h]
    }
  },
  row:{
    label:'Moon flask', noun:'flask', strips:6, width:14, length:30, baseCut:.1, baseY:-.056,
    stops:[[0,0,0],[.1,.016,0],[.18,.026,.007],[.34,.039,.021],[.5,.044,.042],[.64,.039,.062],[.8,.025,.078],[.9,.012,.085],[1,.013,.099]],
    cuts:{base:.02,baseFreq:2,basePhase:.4,wave:.02,waveFreq:7,wavePhase:2},
    slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
    angles:[-50,35,55,-25,40,-45,30],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:.55,
    radius:.0019, tolerance:2.5, wall:.0025,
    gold:{width:1.2,lip:0,foot:1}
  }
}
