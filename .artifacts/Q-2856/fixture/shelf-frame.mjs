export const SHELF_FOV=32
export const SHELF_DIR=normalize([.10,.72,.68])
export const PHONE_STAGE_MAX=420
export const DESKTOP_FILL=.60
export const PHONE_FILL=.80
export const MAX_HEIGHT_FILL=.88
export const BROKEN_MARGIN=.97
export const PAD_SCALE=1.45
export const PAD_Z=0

function normalize(v){
  const l=Math.hypot(...v)
  return v.map(x=>x/l)
}
const dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2]
const sub=(a,b)=>[a[0]-b[0],a[1]-b[1],a[2]-b[2]]
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]

function basis(dir){
  const forward=dir.map(x=>-x)
  const right=normalize(cross(forward,[0,1,0]))
  const up=cross(right,forward)
  return {forward,right,up}
}

export function projectExtent(points,target,dir,b,fovRad,aspect,dist){
  const sinT=Math.sin(fovRad/2),cosT=Math.cos(fovRad/2)
  const tanT=sinT/cosT
  let minX=Infinity,maxX=-Infinity,minY=Infinity,maxY=-Infinity
  for(const p of points){
    const rel=sub(p,target)
    const z=dist-dot(rel,dir)
    if(z<=1e-5)return {w:Infinity,h:Infinity}
    const xc=dot(rel,b.right),yc=dot(rel,b.up)
    const x=xc/(z*tanT*aspect),y=yc/(z*tanT)
    if(x<minX)minX=x;if(x>maxX)maxX=x
    if(y<minY)minY=y;if(y>maxY)maxY=y
  }
  return {w:(maxX-minX)/2,h:(maxY-minY)/2,minX,maxX,minY,maxY}
}

export function fitCamera({mended,broken,target,dir=SHELF_DIR,fovDeg=SHELF_FOV,aspect=1,stageWidth=800}){
  const phone=stageWidth<=PHONE_STAGE_MAX
  const targetW=phone?PHONE_FILL:DESKTOP_FILL
  const maxH=MAX_HEIGHT_FILL
  const brokenMargin=BROKEN_MARGIN
  const fovRad=fovDeg*Math.PI/180
  const b=basis(dir)
  const fits=dist=>{
    const m=projectExtent(mended,target,dir,b,fovRad,aspect,dist)
    const br=projectExtent(broken,target,dir,b,fovRad,aspect,dist)
    return m.w<=targetW&&m.h<=maxH&&br.w<=brokenMargin&&br.h<=brokenMargin
  }
  let lo=.01,hi=8
  for(let i=0;i<28;i++){
    const mid=(lo+hi)/2
    if(fits(mid))hi=mid
    else lo=mid
  }
  const dist=hi
  const m=projectExtent(mended,target,dir,b,fovRad,aspect,dist)
  const br=projectExtent(broken,target,dir,b,fovRad,aspect,dist)
  return {
    dist,targetW,maxH,brokenMargin,
    mended:{w:m.w,h:m.h},broken:{w:br.w,h:br.h},
    mendedFits:{width:m.w<=targetW+1e-4,height:m.h<=maxH+1e-4},
    brokenFits:{width:br.w<=brokenMargin+1e-4,height:br.h<=brokenMargin+1e-4}
  }
}
