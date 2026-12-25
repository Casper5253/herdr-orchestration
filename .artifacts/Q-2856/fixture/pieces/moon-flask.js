import {profile} from '../outline.js'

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
const ROW={
  label:'Moon flask', noun:'flask', strips:6, width:14, length:30, baseCut:.1, baseY:-.056,
  stops:[[0,0,0],[.1,.016,0],[.18,.026,.007],[.34,.039,.021],[.5,.044,.042],[.64,.039,.062],[.8,.025,.078],[.9,.012,.085],[1,.013,.099]],
  cuts:{base:.02,baseFreq:2,basePhase:.4,wave:.02,waveFreq:7,wavePhase:2},
  slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
  angles:[-50,35,55,-25,40,-45,30],
  smoothShading:true, fracture:{}, ovalX:1, ovalZ:.55,
  radius:.0019, tolerance:2.5, wall:.0025,
  gold:{width:1.2,lip:0,foot:1}
}
// u layout: angle/(2π) shifted so the seam falls on the narrow side edge.
// +z broad face sits at u .25, reverse at u .75.

// Height and angle to millimetres on the face, so a circle on the flask is a circle.
const sides=[]
for(let i=0;i<=240;i++){
  const [r,y]=profile(ROW,i/240)
  sides.push([r,y-BASEY])
}
function radiusAt(y){
  for(let i=1;i<sides.length;i++){
    const [r0,y0]=sides[i-1],[r1,y1]=sides[i]
    if(y1>=y&&y1>y0)return r0+(r1-r0)*Math.max(0,(y-y0)/(y1-y0))
  }
  return sides.at(-1)[0]
}
const widths=Array.from({length:513},(_,i)=>radiusAt(i/512*HEIGHT)*1000)
function onFace(u,v){
  const a=(u-.25)*Math.PI*2,k=Math.max(0,Math.min(511.999,v*512)),i=Math.floor(k)
  const wide=widths[i]+(widths[i+1]-widths[i])*(k-i)
  const turn=Math.atan2(Math.sin(a)*ROW.ovalZ,Math.cos(a)*ROW.ovalX)
  return {x:wide*ROW.ovalX*Math.sin(turn),y:v*HEIGHT*1000,front:Math.cos(a)>0}
}
const MOON={x:0,y:47,r:27.5}

function cloud(x,y){
  // One brush pass over the lower third of the moon, thin at both ends.
  const t=(x+34)/66
  if(t<=0||t>=1)return 0
  const middle=35.5+3.2*Math.sin(t*5.2+.4)
  const half=5.2*Math.pow(Math.sin(Math.PI*Math.pow(t,.8)),.7)
  return smooth(half+.8,Math.max(0,half-1.6),Math.abs(y-middle))*(.72+.28*Math.sin(t*3.1+.3))
}

function crescent(x,y){
  // Two circles: what the second leaves of the first is a sickle with two sharp tips.
  return smooth(15.4,14.6,Math.hypot(x,y-50))*smooth(13.6,14.4,Math.hypot(x-6,y-52))
}

function flask(u,v){
  // midnight ground with slow broad brush variation
  const stroke=.5+.5*Math.sin(u*6.3+v*4.1+1.9*Math.sin(v*2.2))
  const patch=.5+.5*Math.sin(u*3.1-v*2.7+.8)
  let col=MIDL.map(c=>c*(1+(stroke-.5)*.10+(patch-.5)*.08))
  // horizon-shelf shading: slightly deeper towards the foot
  col=col.map(c=>c*(1-.12*smooth(.25,.02,v)))
  const {x,y,front}=onFace(u,v)
  if(front){
    // a hand-painted edge: round, with one slow breath in it
    const a=Math.atan2(y-MOON.y,x),r=MOON.r+.35*Math.sin(a*2+.6)
    const edge=smooth(r+.45,r-.45,Math.hypot(x-MOON.x,y-MOON.y))
    const tone=.95+.05*Math.sin(x*.11+1.1)*Math.cos(y*.09)
    if(edge>0)col=mix(col,PARL.map(c=>c*tone),edge)
    const cl=cloud(x,y)
    if(cl>0)col=mix(col,SMOL,cl*.85)
  }else{
    const cr=crescent(x,y)
    if(cr>0)col=mix(col,PARL.map(c=>c*.97),cr*.95)
  }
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
  row:ROW
}
