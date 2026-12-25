// Plan dimensions are millimetres. The mushroom knob is a turned attachment carried by the centre shard.
const span=150
const TAU=Math.PI*2
const ice=[211,229,232]
const milk=[252,244,227]
const frost=[103,147,170]
const clove=[73,54,55]
const mix=(a,b,t)=>a.map((c,i)=>c+(b[i]-c)*t)
const clamp01=v=>Math.max(0,Math.min(1,v))
function smooth(a,b,x){
  const t=clamp01((x-a)/(b-a))
  return t*t*(3-2*t)
}
function angleDelta(a,b){
  return Math.atan2(Math.sin(a-b),Math.cos(a-b))
}
const stops=[[0,0,0],[.1,.013,0],[.3,.027,-.002],[.59,.046,-.008],[.86,.062,-.018],[1,.065,-.024]]
function radiusFlow(){
  const n=stops.length,d=[],m=[]
  for(let i=0;i<n-1;i++)d.push((stops[i+1][1]-stops[i][1])/(stops[i+1][0]-stops[i][0]))
  for(let i=0;i<n;i++){
    const a=d[i-1]??d[i],b=d[i]??d[i-1]
    m.push(a*b<=0?0:2*a*b/(a+b))
  }
  return m
}
const radiusSlopes=radiusFlow()
function profileRadius(u){
  u=clamp01(u)
  let i=0
  while(i<stops.length-2&&u>stops[i+1][0])i++
  const [u0,r0]=stops[i],[u1,r1]=stops[i+1],h=u1-u0,k=(u-u0)/h,k2=k*k,k3=k2*k
  return (2*k3-3*k2+1)*r0+(k3-2*k2+k)*h*radiusSlopes[i]+(3*k2-2*k3)*r1+(k3-k2)*h*radiusSlopes[i+1]
}
function uForRadius(radius){
  let lo=.1,hi=1
  for(let n=0;n<34;n++){
    const mid=(lo+hi)/2
    if(profileRadius(mid)<radius)lo=mid;else hi=mid
  }
  return (lo+hi)/2
}
function cutAngle(i,u,row){
  const t=clamp01((u-row.baseCut)/(1-row.baseCut))
  const sector=TAU/row.strips,a=sector*i,c=row.cuts
  return a+c.base*Math.sin(c.baseFreq*a+c.basePhase)*(1-t)+c.wave*Math.sin(Math.PI*t)*Math.sin(c.waveFreq*t+c.wavePhase*a)
}
function localCut(theta,r,row){
  const sector=TAU/row.strips
  const k=Math.round(theta/sector)
  const seam=cutAngle(k,uForRadius(Math.min(r,.0649)),row)
  return {k,rel:angleDelta(theta,seam),seam}
}
function frostStrokes(theta,r,row){
  if(r<.048||r>.060)return {blue:0,mask:0}
  const {rel}=localCut(theta,r,row)
  const cross=rel*r*1000
  const mask=1-smooth(1.1,1.65,Math.abs(cross))
  const dr=r*1000-49
  if(dr<0||dr>6.5)return {blue:0,mask}
  let blue=0
  for(const side of [-1,1]){
    const curve=side*(1.65+.42*dr+.18*Math.sin(Math.PI*dr/6))
    const width=1.60-.70*dr/6
    const amount=(1-smooth(width/2-.22,width/2+.22,Math.abs(cross-curve)))*smooth(.1,.8,dr)*(1-smooth(5.2,6.2,dr))
    if(amount>0)blue=Math.max(blue,amount*(.83+.09*Math.sin(dr*1.3+side*.7)+.04*Math.sin(cross*.8)))
  }
  return {blue:clamp01(blue),mask}
}
function knotMark(x,z){
  // One short curved brush stroke: a loose knot swelling in the middle and tapering to both ends.
  const u=x/2.35
  if(Math.abs(u)>=1)return 0
  const centre=.42*Math.sin(u*Math.PI*.92)+.10*Math.sin(u*Math.PI*2.1)
  const width=.34+.38*Math.sin(Math.PI*(u+1)/2)
  const d=Math.abs(z-centre)
  return (1-smooth(width-.10,width+.10,d))*(.90+.10*Math.cos(u*Math.PI))
}
function snowBase(x,z,theta,r,crown){
  const grain=1.25*Math.sin(x*.23+z*.19)+.85*Math.cos((x-z)*.31)+.35*Math.sin(r*1300*.0007)
  const outer=smooth(15,58,r)
  let rgb=mix(milk,ice,outer*.86+(crown?.08:0))
  const lobeLift=crown?.055*(.5+.5*Math.cos(6*theta))*smooth(38,64,r):.018*smooth(30,64,r)
  rgb=mix(rgb,[255,255,255],Math.max(0,lobeLift))
  return rgb.map(c=>c+grain*(crown?1:.55))
}
function paintFace(crown){
  return (row,size)=>{
    const data=new Uint8ClampedArray(size*size*4)
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=((i+.5)/size-.5)*span,z=(.5-(j+.5)/size)*span
      const rmm=Math.hypot(x,z),r=rmm/1000,theta=Math.atan2(x,z)
      let rgb=snowBase(x,z,theta,rmm,crown)
      if(!crown){
        const knot=knotMark(x,z)
        if(knot>0)rgb=mix(rgb,clove,clamp01(knot))
      }
      if(crown){
        const stroke=frostStrokes(theta,r,row)
        const amount=stroke.blue*(1-stroke.mask)
        if(amount>0){
          const tonal=.035*Math.sin(x*.41-z*.23)+.02*Math.sin((x+z)*.67)
          rgb=mix(rgb,frost.map(c=>c*(1+tonal)),amount)
        }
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
  route:'snow-lid', order:120, flowers:false,
  attach:[
    {shard:7, turn:[
      [.005,.0162],[.005,.0194],[.0054,.0206],[.0065,.0215],[.008,.0224],
      [.008,.0238],[.0072,.0252],[.0053,.0266],[.0027,.0276],[.0008,.0282]
    ], colour:{x:0,y:.024,z:0}}
  ],

  paint:{
    size:1024, inside:paintFace(true), outside:paintFace(false),
    projection:({x,z})=>[.5+x*1000/span,.5+z*1000/span]
  },
  row:{
    label:'Snow lid', noun:'lid', hand:'Turn the lid to follow each frost pair, then close the breaks around the seated knob.', level:4, pattern:7, patternSeed:0,
    strips:6, width:14, length:22, baseCut:.1, wall:.0032, baseY:.014,
    stops:stops.map(stop=>[...stop]),
    fracture:{},
    rimWave:{freq:6,ampR:.078,ampY:0,start:.52},
    cuts:{base:-0.08,baseFreq:2,basePhase:.3,wave:-0.12,waveFreq:2,wavePhase:3},
    slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
    angles:[35,-45,25,-30,40,-20,50], radius:.0023, tolerance:3.2, ovalX:1, ovalZ:1,
    gold:{width:1.2,lip:0,foot:1}
  }
}
