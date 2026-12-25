// Millimetres in plan. Cut zero on the inside runs from the lip at z=57.93
// through (-.48,53) and (-.55,46). Only the repair joins fruit to leaf.
const span=134
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}

function pear(x,z,rice){
  // A single curved brush stroke with a thin vein of bare slip.
  const t=(x+.85)/18
  if(t>0&&t<1){
    const mid=53-9*t+2*Math.sin(Math.PI*t)
    const w=4.2*Math.sin(Math.PI*t)**.78
    const leaf=smooth(w+.25,w-.25,Math.abs(z-mid))
    if(leaf>0){
      const vein=smooth(.3,0,Math.abs(z-mid+.45*Math.sin(Math.PI*t)))*smooth(.04,.18,t)*(1-t)
      return mix(rice,[56,92,59],leaf*(.94-.55*vein))
    }
  }

  // A full belly and two uneven shoulders taper into the missing stalk.
  const h=z-34
  if(h < -17||h>12)return rice
  const shoulder=smooth(-2,12,h)
  const dx=x+1.5-.95*shoulder
  const width=h<0?18*Math.sqrt(1-(h/17)**2)
    :18-14*smooth(0,dx<0?10:12,h)-4*smooth(10,12,h)
  const bristle=.24*Math.sin(z*1.7+x*.5)+.12*Math.sin(z*4.6-x*1.4)
  const edge=smooth(-.4,.55,width-Math.abs(dx)+bristle)
  if(!edge)return rice
  const wash=.74+.25*smooth(-16,1,h)+.04*Math.sin(x*2+z*.5)
  const blush=smooth(2,18,dx-h*.3)
  const shine=smooth(1,0,((x+10+.27*h)/3)**2+((h+3)/6)**2)
  const freckles=smooth(.95,1,Math.sin(x*3.1+z)*Math.cos(z*4-x*.75))
  let pigment=mix([180,187,80],[204,128,55],.65*blush)
  pigment=mix(pigment,[111,110,43],.48*freckles)
  return mix(rice,pigment,edge*wash*(1-.65*shine))
}

function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      const r=Math.hypot(x,z/row.ovalZ)
      const grain=1.6*Math.sin(x*.45+z*.28)+1.2*Math.cos(r*1.7)
      const rice=[244+grain,231+grain,203+grain]
      const ring=inside?25:20
      const line=smooth(.72,.18,Math.abs(r-ring+.18*Math.sin(x*.35)))
      const slip=mix(rice,[143,136,68],line*(inside ? .24 : .74))
      const rgb=inside?pear(x,z,slip):slip
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

export default {
  route:'pear-saucer', hash:'pear', order:50, flowers:false,
  paint:{
    size:512, inside:paintFace(true), outside:paintFace(false),
    projection:({x,z})=>[.5+x*1000/span,.5+z*1000/span]
  },
  row:{
    label:'Pear saucer', noun:'saucer', smoothShading:true, strips:6, width:10, length:18, baseCut:.12, wall:.0034, baseY:-.032,
    stops:[[0,0,0],[.12,.017,0],[.27,.024,0],[.37,.029,.003],[.46,.034,.004],[.74,.051,.009],[.9,.060,.015],[1,.064,.021]],
    cuts:{base:.030,baseFreq:3,basePhase:.7,wave:.026,waveFreq:6,wavePhase:4},
    slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
    angles:[-50,35,55,-25,40,-45,30], radius:.0027, tolerance:4, ovalX:1, ovalZ:.95,
    gold:{width:1.25,lip:0,foot:1},
    fracture:{seed:1102,cracks:4,forks:1,impactR:.62,impactDeg:80,baseDeg:35}
  }
}
