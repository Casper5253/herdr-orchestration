// 12 · Orchid flowerpot. Blue-white porcelain, three broad mulberry orchid
// blooms with chalk throats, imperfect bottle-green leaves, short brown
// stalks aiming inward to the front seam at different heights.
// Paint wraps once around the wall: u is angle, v is height. The pot is
// round, so the unwrap is uniform. All variation slower than 8 texels.
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
function smooth(a,b,x){
  const t=Math.max(0,Math.min(1,(x-a)/(b-a)))
  return t*t*(3-2*t)
}
const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16)/255)
const lin=c=>Math.pow(c,2.2),unlin=c=>Math.pow(c,1/2.2)
const BLUEWHITE=hex('#E2EEEB').map(lin),MULBERRY=hex('#993D68').map(lin)
const CHALK=hex('#FFF1D1').map(lin),GREEN=hex('#235C51').map(lin),BROWN=[.16,.09,.05].map(lin)

const HEIGHT=.091,BASEY=-.045

// distance to a tapering curved brush stroke: quadratic bend, half-width
// wa at the root thinning to wb at the tip. returns {d,w,t}
function curveStroke(u,v,u0,v0,um,vm,u1,v1,wa,wb){
  // project onto the quadratic bezier by coarse sampling then refine once
  let bestT=0,bestD=1e9,bx=0,bz=0
  for(let k=0;k<=24;k++){
    const t=k/24,s=1-t
    const x=s*s*u0+2*s*t*um+t*t*u1,y=s*s*v0+2*s*t*vm+t*t*v1
    const d=(u-x)*(u-x)+(v-y)*(v-y)
    if(d<bestD){bestD=d;bestT=t;bx=x;bz=y}
  }
  return {d:Math.sqrt(bestD),w:wa+(wb-wa)*bestT,t:bestT}
}

// one orchid bloom centred (cu,cv): five petals fanning from the throat,
// each petal one tapering curved stroke, plus the chalk throat
function bloom(u,v,cu,cv,scale,lean){
  let petal=0
  // petal directions: two up, two lateral, one lower lip — fanning angles
  const fans=[[-.9,1.5],[.9,1.5],[-1.9,.5],[1.9,.5],[0,-1.6]]
  for(const [dx,dy] of fans){
    const len=scale*(dy<0?.75:1)
    const u1=cu+(dx*scale*.55+lean*.02),v1=cv+dy*scale*.55
    const um=cu+dx*scale*.22,v1m=cv+dy*scale*.30
    const st=curveStroke(u,v,cu,cv,um,v1m,u1,v1,scale*.30,scale*.10)
    petal=Math.max(petal,smooth(st.w,st.w*.55,st.d))
  }
  // throat: small chalk cup low in the centre
  const dt=Math.hypot((u-cu)/(scale*.16),(v-cv-scale*.06)/(scale*.12))
  const throat=smooth(1,.72,dt)
  return {petal,throat}
}

function leaf(u,v,u0,v0,um,vm,u1,v1,wa,wb,blob){
  const st=curveStroke(u,v,u0,v0,um,vm,u1,v1,wa,wb)
  let a=smooth(st.w,st.w*.5,st.d)
  if(blob){
    const d=Math.hypot(u-u1,v-v1)
    a=Math.max(a,smooth(wb*2.2,wb*1.1,d))
  }
  return a
}

function pot(u,v){
  // design in millimetres: x runs once around the pot, y up the wall
  const x=u*330,y=v*HEIGHT*1000
  // blue-white ground with slow broad brush variation
  const stroke=.5+.5*Math.sin(x*.021+y*.037+1.6*Math.sin(y*.021))
  const patch=.5+.5*Math.sin(x*.013-y*.023+1.1)
  let col=BLUEWHITE.map(c=>c*(1+(stroke-.5)*.07+(patch-.5)*.05))
  col=col.map(c=>c*(1-.06*smooth(27,2,y)))

  // one broad tapering curved stroke in mm; returns {d,w,t}
  function strokeMm(x0,y0,xm,ym,x1,y1,wa,wb){
    let bestT=0,bestD=1e9
    for(let k=0;k<=48;k++){
      const t=k/48,s=1-t
      const px=s*s*x0+2*s*t*xm+t*t*x1,py=s*s*y0+2*s*t*ym+t*t*y1
      const d=(x-px)*(x-px)+(y-py)*(y-py)
      if(d<bestD){bestD=d;bestT=t}
    }
    for(let k=0;k<=8;k++){
      const t=Math.max(0,Math.min(1,bestT+(k-4)/4/48)),s=1-t
      const px=s*s*x0+2*s*t*xm+t*t*x1,py=s*s*y0+2*s*t*ym+t*t*y1
      const d=(x-px)*(x-px)+(y-py)*(y-py)
      if(d<bestD){bestD=d;bestT=t}
    }
    return {d:Math.sqrt(bestD),w:wa+(wb-wa)*bestT,t:bestT}
  }
  // broad petal: ellipse centred along its direction, soft edge
  function petalMm(cx,cy,dirx,diry,len,wid){
    const dl=Math.hypot(dirx,diry),nx=dirx/dl,ny=diry/dl
    const px=cx+nx*len*.42,py=cy+ny*len*.42
    const dx=x-px,dy=y-py
    const a=dx*nx+dy*ny,b=-dx*ny+dy*nx
    const e=(a/(len*.52))**2+(b/(wid*.5))**2
    return smooth(1,.8,e)
  }
  function bloomMm(cx,cy,sc,lean){
    let p=0
    const fans=[[-.7,1,.95],[.7,1,.95],[-1.7,.35,.8],[1.7,.35,.8],[.1,-1.3,.72]]
    for(const [dx,dy,fs] of fans){
      p=Math.max(p,petalMm(cx,cy,dx+lean*.3,dy,sc*fs,sc*.66*fs))
    }
    const dt=((x-cx)/(sc*.20))**2+((y-cy-sc*.10)/(sc*.15))**2
    return {petal:p,throat:smooth(1,.7,dt)}
  }

  // two imperfect leaves rising low, hugging the front
  const st1=strokeMm(148,12,132,40,120,66,8.5,2.4)   // the too-thick one
  const st2=strokeMm(182,10,196,38,192,60,4.2,1.8) // ending in a little blob
  let leaves=smooth(st1.w,st1.w*.5,st1.d)*.9+smooth(st2.w,st2.w*.5,st2.d)*.9
  leaves=Math.min(1,leaves)
  const blobd=Math.hypot(x-192,y-60)
  leaves=Math.max(leaves,smooth(4.4,2.2,blobd)*.9)

  // three blooms fanning around the front, leaning inward
  const blooms=[[126,58,19,.5],[190,62,18,-.4],[158,40,20,.1]]
  let petalA=0,throatA=0
  for(const [bx,by,sc,lean] of blooms){
    const b=bloomMm(bx,by,sc,lean)
    petalA=Math.max(petalA,b.petal)
    throatA=Math.max(throatA,b.throat)
  }
  // short brown stalks: each aims inward to the front seam at a different height
  let stalkA=0
  const stalks=[[126,58,156,34],[190,62,166,46],[158,40,159,28]]
  for(const [x0,y0,x1,y1] of stalks){
    const st=strokeMm(x0,y0-6,(x0+x1)/2,(y0+y1)/2-6,x1,y1,1.3,.6)
    stalkA=Math.max(stalkA,smooth(st.w,st.w*.45,st.d))
  }
  if(stalkA>0)col=mix(col,BROWN,stalkA*.7)
  if(leaves>0)col=mix(col,GREEN,Math.min(1,leaves)*.88)
  if(petalA>0){
    const tone=.94+.06*Math.sin(x*.021+y*.031)
    col=mix(col,MULBERRY.map(c=>c*tone),petalA)
  }
  if(throatA>0)col=mix(col,CHALK,throatA)
  return col
}

function paintFace(){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const u=(i+.5)/size,v=1-(j+.5)/size
      const rgb=pot(u,v).map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

const face=paintFace()

export default {
  route:'orchid-pot', order:120, flowers:false,
  paint:{
    size:1024, inside:face, outside:face, wrap:true,
    projection:({x,y,z})=>{
      const a=Math.atan2(x,z)/(Math.PI*2)
      let u=a+.5 // texture seam on the back; front (angle 0) centres at u .5
      u=u-Math.floor(u)
      const h=Math.max(0,Math.min(1,(y-BASEY)/HEIGHT))
      return [u,h]
    }
  },
  row:{
    label:'Orchid pot', noun:'pot', strips:6, width:10, length:22, baseCut:.1, baseY:-.045,
    stops:[[0,0,0],[.1,.026,0],[.2,.035,.004],[.72,.049,.068],[.82,.05,.077],[.88,.056,.079],[1,.057,.091]],
    cuts:{base:.025,baseFreq:2,basePhase:.4,wave:.02,waveFreq:6,wavePhase:2},
    slots:[[-.150,.070],[-.135,-.010],[-.130,-.085],[-.035,-.112],[.060,-.108],[.140,-.070],[.148,.065]],
    angles:[-50,35,55,-25,40,-45,30],
    smoothShading:true, fracture:{}, ovalX:1, ovalZ:1,
    radius:.0019, tolerance:2.5, wall:.004,
    gold:{width:1.2,lip:0,foot:1}
  }
}
