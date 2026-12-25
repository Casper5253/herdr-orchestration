// Millimetres in plan. The turned pedestal uses the sheet profile in metres below the deck.
const span=300
const smoke=[82,116,134]
const smokeDark=[55,82,99]
const heronWhite=[255,245,220]
const ink=[32,31,29]
const waterBlue=[153,188,202]
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
const clamp01=v=>Math.max(0,Math.min(1,v))
function smooth(a,b,x){
  const t=clamp01((x-a)/(b-a))
  return t*t*(3-2*t)
}
function catmull(points,t){
  const n=points.length-1
  const scaled=clamp01(t)*n
  const i=Math.min(n-1,Math.floor(scaled))
  const u=scaled-i
  const P=k=>points[Math.max(0,Math.min(points.length-1,k))]
  const p0=P(i-1),p1=P(i),p2=P(i+1),p3=P(i+2)
  return [0,1].map(m=>.5*((2*p1[m])+(-p0[m]+p2[m])*u+(2*p0[m]-5*p1[m]+4*p2[m]-p3[m])*u*u+(-p0[m]+3*p1[m]-3*p2[m]+p3[m])*u*u*u))
}
function curveStroke(x,z,points,width,soft=.55){
  const maxWidth=typeof width==='function'?22:Math.max(width[0],width[1])
  const xs=points.map(p=>p[0]),zs=points.map(p=>p[1])
  if(x<Math.min(...xs)-maxWidth||x>Math.max(...xs)+maxWidth||z<Math.min(...zs)-maxWidth||z>Math.max(...zs)+maxWidth)return 0
  let best=Infinity,bestT=0,bestW=0
  const segments=(points.length-1)*18
  for(let i=0;i<segments;i++){
    const t0=i/segments,t1=(i+1)/segments
    const a=catmull(points,t0),b=catmull(points,t1)
    const dx=b[0]-a[0],dz=b[1]-a[1],len2=dx*dx+dz*dz||1
    const q=clamp01(((x-a[0])*dx+(z-a[1])*dz)/len2)
    const px=a[0]+dx*q,pz=a[1]+dz*q
    const d=Math.hypot(x-px,z-pz)
    if(d<best){
      best=d;bestT=(i+q)/segments
      const wt=typeof width==='function'?width(bestT):width[0]+(width[1]-width[0])*bestT
      bestW=wt*(.96+.04*Math.sin(bestT*17+x*.11-z*.07))
    }
  }
  return 1-smooth(bestW/2-soft,bestW/2+soft,best)
}
function heron(x,z){
  let white=0
  const add=v=>{if(v>white)white=v}
  // Body: one broad tapered curve, narrow at the tail and fullest along the 36 mm belly ring.
  add(curveStroke(x,z,[[-25,34],[-7,37],[10,37],[29,33]],t=>4+24*Math.sin(Math.PI*Math.min(1,t*.84+.10))**.66,.9))
  // Neck: one continuous S folded upward from the chest.
  add(curveStroke(x,z,[[26,32],[34,23],[34,13],[27,3],[23,-9],[27,-19],[37,-27]],[8.0,4.3],.6))
  // Head and white beak base.
  add(curveStroke(x,z,[[34,-28],[42,-27],[49,-24]],t=>10.5-3.0*t,.5))
  add(curveStroke(x,z,[[45,-25],[58,-23],[71,-20]],[4.0,1.3],.35))
  return clamp01(white)
}
function heronDetail(x,z,base){
  let rgb=base
  // Smoke wing line left inside the white body.
  const wing=curveStroke(x,z,[[-8,35],[7,39],[25,34]],[4.8,1.2],.35)
  if(wing>0)rgb=mix(rgb,smokeDark,wing*.42)
  // Eye and black-tipped beak, each a short curved stroke.
  const eye=curveStroke(x,z,[[40.7,-27.2],[42.4,-26.9]],[1.35,.55],.12)
  if(eye>0)rgb=mix(rgb,ink,eye)
  const tip=curveStroke(x,z,[[61,-22.7],[72,-20.5],[82,-18.3]],[2.5,.25],.25)
  if(tip>0)rgb=mix(rgb,ink,tip)
  return rgb
}
function water(x,z){
  const r=Math.hypot(x,z),theta=Math.atan2(x,z)
  if(r<99||r>112)return 0
  let amount=0
  const arcs=[[-.24,.62,105.0,2.1],[.72,1.48,105.8,1.55],[-1.35,-.48,104.4,1.75],[1.68,2.55,105.5,1.45],[-2.72,-1.72,106.0,1.35]]
  for(const [a0,a1,rr,w] of arcs){
    const t=(theta-a0)/(a1-a0)
    if(t<0||t>1)continue
    const wave=rr+1.2*Math.sin(t*Math.PI*2+a0*2.3)+.35*Math.sin(t*Math.PI*5)
    const width=w*(.72+.28*Math.sin(Math.PI*t))
    amount=Math.max(amount,(1-smooth(width/2-.35,width/2+.35,Math.abs(r-wave)))*Math.sin(Math.PI*t)**.35)
  }
  return clamp01(amount)
}
function baseGlaze(x,z,crown){
  const r=Math.hypot(x,z)
  const grain=1.8*Math.sin(x*.16+z*.11)+1.2*Math.cos((x-z)*.13)+.55*Math.sin(r*.21)
  let rgb=smoke.map(c=>c+grain)
  rgb=mix(rgb,smokeDark,crown?.10+.10*smooth(112,137,r):.18)
  return rgb
}
function paintFace(crown){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      let rgb=baseGlaze(x,z,crown)
      if(crown){
        const ripples=water(x,z)
        if(ripples>0)rgb=mix(rgb,waterBlue,ripples*.82)
        const bird=heron(x,z)
        if(bird>0)rgb=mix(rgb,heronWhite,bird*.97)
        if(bird>.08)rgb=heronDetail(x,z,rgb)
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
  route:'heron-stand', order:130, flowers:false,
  attach:[
    {shard:9, turn:[[.049,-.082],[.047,-.076],[.016,-.063],[.0145,-.033],[.0275,-.02]],
     colour:{x:.064,y:-.024,z:0}}
  ],
  paint:{
    size:1024, inside:paintFace(true), outside:paintFace(false),
    projection:({x,z})=>[.5+x*1250/span,.5+z*1250/span] // the painting is drawn for a 274 mm deck, the deck is 220
  },
  row:{
    label:'Heron stand', noun:'stand', hand:'Turn the wide deck to follow the heron seams, then close the breaks around the pedestal seat.', level:6, pattern:9, patternSeed:0,
    strips:8, width:10, length:18, baseCut:.1, wall:.004, baseY:-.02,
    stops:[[0,0,0],[.1,.029,0],[.42,.059,.001],[.82,.098,.003],[.94,.107,.007],[1,.11,.01]],
    fracture:{},
    cuts:{base:.03,baseFreq:2,basePhase:1.1,wave:.03,waveFreq:8,wavePhase:2},
    slots:[[-.165,.08],[-.168,-.012],[-.165,-.105],[-.055,-.152],[.055,-.152],[.165,-.105],[.168,-.012],[.165,.08],[0,.138]],
    angles:[-50,35,55,-25,40,-45,30,-35,60], radius:.0019, tolerance:2.5, ovalX:1, ovalZ:1,
    gold:{width:1.2,lip:0,foot:1}
  }
}
