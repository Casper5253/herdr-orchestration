export function honeyGlazePixels(spec,size=1024){
  const d=new Uint8ClampedArray(size*size*4)
  const hex=h=>[1,3,5].map(i=>parseInt(h.slice(i,i+2),16))
  const base=hex(spec.base),amber=hex(spec.amber),tip=hex(spec.tip??'#b8681a')
  const ss=(a,b,t)=>{const k=Math.max(0,Math.min(1,(t-a)/(b-a)));return k*k*(3-2*k)}
  const runs=(spec.runs??[]).map(([a,len,width])=>({a:a*Math.PI/180,len,width}))
  for(let py=0;py<size;py++)for(let px=0;px<size;px++){
    const nx=(px/(size-1)*2-1)*1.02,nz=(py/(size-1)*2-1)*1.02
    const r=Math.hypot(nx,nz),theta=Math.atan2(nz,nx)
    let t=0.5+.5*Math.sin(nx*19+nz*29),grain=.985+.03*t
    let rgb=[base[0]*grain,base[1]*grain,base[2]*grain]
    const inner=(spec.rim??.74)+.035*Math.sin(3*theta+.5)+.022*Math.sin(7*theta+1.2)+.013*Math.sin(13*theta+.3)
    const rimAmt=ss(inner,inner+.035,r)
    let amberAmt=rimAmt,tipAmt=0
    for(const run of runs){
      const tRun=(1-r)/run.len
      if(tRun<-.12||tRun>1.22)continue
      const dth=Math.atan2(Math.sin(theta-run.a),Math.cos(theta-run.a))
      const perp=Math.abs(dth)*Math.max(r,.001)
      const tc=Math.max(0,Math.min(1,tRun))
      const half=run.width*(1-.26*tc)
      const soft=Math.max(.006,run.width*.22)
      const bodyEdge=1-ss(half-soft,half+soft,perp)
      const bodyR=ss(1-run.len-.012,1-run.len+.012,r)*(1-ss(1.002,1.02,r))
      const body=bodyEdge*bodyR
      const rEnd=1-run.len
      const endD=Math.hypot(nx-rEnd*Math.cos(run.a),nz-rEnd*Math.sin(run.a))
      const capR=run.width*.86
      const cap=1-ss(capR-soft,capR+soft,endD)
      const amount=Math.max(body,cap)
      if(amount>amberAmt)amberAmt=amount
      if(amount>0)tipAmt=Math.max(tipAmt,amount*ss(.8,1,tc))
    }
    if(amberAmt>0){
      const col=[amber[0]+(tip[0]-amber[0])*tipAmt,amber[1]+(tip[1]-amber[1])*tipAmt,amber[2]+(tip[2]-amber[2])*tipAmt]
      for(let k=0;k<3;k++)rgb[k]=rgb[k]+(col[k]-rgb[k])*amberAmt
    }
    const o=(py*size+px)*4
    d[o]=Math.max(0,Math.min(255,Math.round(rgb[0])));d[o+1]=Math.max(0,Math.min(255,Math.round(rgb[1])));d[o+2]=Math.max(0,Math.min(255,Math.round(rgb[2])));d[o+3]=255
  }
  return d
}

export function honeyGlazeTransform(row){
  const xr=Math.max(...row.stops.map(s=>s[1]))*row.ovalX,zr=Math.max(...row.stops.map(s=>s[1]))*row.ovalZ
  const xMin=-xr*1.02,xMax=xr*1.02,zMin=-zr*1.02,zMax=zr*1.02
  return {
    uMin:.9+xMin*2.35,uMax:.9+xMax*2.35,
    vMin:.35+zMin*2.32,vMax:.35+zMax*2.32,
  }
}
