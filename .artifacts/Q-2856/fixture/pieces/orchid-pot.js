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

// Millimetres: x runs around the pot from the front seam, y up the wall.
// One brush stroke along a bend, a wide at the root and b wide at the tip.
function stroke([x0,y0],[xm,ym],[x1,y1],a,b){
  const points=Array.from({length:41},(_,k)=>{
    const t=k/40,s=1-t
    return [s*s*x0+2*s*t*xm+t*t*x1,s*s*y0+2*s*t*ym+t*t*y1]
  })
  const reach=Math.max(a,b)+1,xs=points.map(p=>p[0]),ys=points.map(p=>p[1])
  const left=Math.min(...xs)-reach,right=Math.max(...xs)+reach,low=Math.min(...ys)-reach,high=Math.max(...ys)+reach
  return (x,y)=>{
    if(x<left||x>right||y<low||y>high)return 0
    let best=1e9,at=0
    for(let k=0;k<41;k++){
      const dx=x-points[k][0],dy=y-points[k][1],d=dx*dx+dy*dy
      if(d<best){best=d;at=k/40}
    }
    const w=a+(b-a)*at
    return smooth(w+.5,w-.5,Math.sqrt(best))
  }
}
// A petal is an egg: narrow at the throat, full and round toward the end.
function petal(x,y,angle,length,width){
  const along=x*Math.cos(angle)+y*Math.sin(angle),across=y*Math.cos(angle)-x*Math.sin(angle)
  const t=along/length
  if(t<=0||t>=.99)return {a:0,t:0,across:0}
  const w=width*Math.sqrt(Math.max(0,1-((t-.62)/(t<.62?.66:.38))**2))
  return {a:smooth(.5,-.5,Math.abs(across)-w),t,across:across/width}
}
// Three slim petals behind, two broad ones in front, a small dark lip below.
const FAN=[[90,1,.24],[215,.92,.24],[325,.92,.24],[158,1,.46],[22,1,.46]]
const BLOOMS=[[-33,57,18,8],[24,60,17,-10],[-6,35,18,3]]
// One leaf came out too thick, the other ends in a little blob.
const LEAVES=[stroke([-7,4],[-22,16],[-30,38],5.6,1.4),stroke([8,4],[20,12],[33,33],2.8,1.1)]
// Each stalk reaches the front seam at its own height.
const STALKS=[42,50,24].map((height,i)=>{
  const [cx,cy]=BLOOMS[i]
  return stroke([cx,cy-3],[cx/2,(cy+height)/2-4],[0,height],1.1,.7)
})

function pot(u,v,inside){
  const x=(u-.5)*285,y=v*HEIGHT*1000
  const slow=.5+.5*Math.sin(x*.024+y*.037+1.6*Math.sin(y*.021))
  let col=BLUEWHITE.map(c=>c*(1+(slow-.5)*.07)*(1-.06*smooth(27,2,y)))
  if(inside||Math.abs(x)>75)return col
  const leaves=Math.max(LEAVES[0](x,y),LEAVES[1](x,y),smooth(3.7,2.7,Math.hypot(x-33.5,y-34)))
  if(leaves>0)col=mix(col,GREEN.map(c=>c*(1+.25*slow)),leaves*.94)
  for(const stalk of STALKS){
    const a=stalk(x,y)
    if(a>0)col=mix(col,BROWN,a*.85)
  }
  for(const [cx,cy,size,lean] of BLOOMS){
    if(Math.hypot(x-cx,y-cy)>size*1.2)continue
    for(const [degrees,long,wide] of FAN){
      const p=petal(x-cx,y-cy,(degrees+lean)*Math.PI/180,size*long,size*wide)
      if(p.a<=0)continue
      // Darker at the throat and along the middle, lighter at the edge, as one loaded brush leaves it.
      const tone=.78+.5*p.t+.22*p.across*p.across
      col=mix(col,MULBERRY.map((c,k)=>Math.min(1,c*tone+(k?.02:.03)*p.t)),p.a)
    }
    const lip=petal(x-cx,y-cy,(270+lean)*Math.PI/180,size*.62,size*.27)
    if(lip.a>0)col=mix(col,MULBERRY.map(c=>c*.45),lip.a)
    const throat=smooth(size*.17,size*.11,Math.hypot(x-cx,(y-cy+size*.06)*1.15))
    if(throat>0)col=mix(col,CHALK,throat)
  }
  return col
}

function paintFace(inside){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const u=(i+.5)/size,v=1-(j+.5)/size
      const rgb=pot(u,v,inside).map(c=>Math.max(0,Math.min(255,Math.round(255*unlin(Math.max(0,c))))))
      data.set(rgb,(j*size+i)*4)
      data[(j*size+i)*4+3]=255
    }
    return data
  }
}

export default {
  route:'orchid-pot', order:120, flowers:false,
  paint:{
    size:1024, inside:paintFace(true), outside:paintFace(false), wrap:true,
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
