import * as T from 'three'

// The outline of a row, apart from the wall, so a painting can follow it too.
// One flowing outline through the same stops: monotone cubics, so it never bulges past a stop.
const flows=new WeakMap()
function flow(stops){
  let made=flows.get(stops)
  if(made)return made
  const n=stops.length
  const slopes=axis=>{
    const d=[],m=[]
    for(let i=0;i<n-1;i++)d.push((stops[i+1][axis]-stops[i][axis])/(stops[i+1][0]-stops[i][0]))
    for(let i=0;i<n;i++){
      const a=d[i-1]??d[i],b=d[i]??d[i-1]
      m.push(a*b<=0?0:2*a*b/(a+b))
    }
    return m
  }
  made=[slopes(1),slopes(2)]
  flows.set(stops,made)
  return made
}
function flowing(shape,u){
  const {stops}=shape,[mr,my]=flow(stops)
  let i=0
  while(i<stops.length-2&&u>stops[i+1][0])i++
  const [u0,r0,y0]=stops[i],[u1,r1,y1]=stops[i+1],h=u1-u0,k=(u-u0)/h,k2=k*k,k3=k2*k
  const at=(a,b,ma,mb)=>(2*k3-3*k2+1)*a+(k3-2*k2+k)*h*ma+(3*k2-2*k3)*b+(k3-k2)*h*mb
  return [at(r0,r1,mr[i],mr[i+1]),shape.baseY+at(y0,y1,my[i],my[i+1])]
}
function profile(shape,u){
  u=T.MathUtils.clamp(u,0,1)
  if(shape.fracture)return flowing(shape,u)
  for(let i=0;i<shape.stops.length-1;i++){
    const [u0,r0,y0]=shape.stops[i],[u1,r1,y1]=shape.stops[i+1]
    if(u>u1)continue
    const k=T.MathUtils.smoothstep((u-u0)/(u1-u0),0,1)
    return [T.MathUtils.lerp(r0,r1,k),shape.baseY+T.MathUtils.lerp(y0,y1,k)]
  }
  const [,r,y]=shape.stops.at(-1)
  return [r,shape.baseY+y]
}
export {profile}
