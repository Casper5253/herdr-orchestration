export const RENDER_PIXEL_BUDGET=1080*720
const FRAME_WINDOW=60,MIN_FRAMES=45,SLOW_P95_MS=20,STEP_DOWN=.8

export function renderScaleOverride(value){
  if(value==null||value==='')return null
  const ratio=Number(value)
  if(!Number.isFinite(ratio))return null
  return Math.min(4,Math.max(.25,ratio))
}

export function budgetRenderScale(width,height,deviceRatio=1,budget=RENDER_PIXEL_BUDGET){
  if(!(width>0)||!(height>0))return 1
  return Math.min(deviceRatio||1,Math.sqrt(budget/(width*height)))
}

export function createRenderScale({override=null}={}){
  const fixed=renderScaleOverride(override)
  const frames=[]
  let width=0,height=0,deviceRatio=1,base=1,current=fixed??1
  let stepped=false,step=null,stroke=false
  function resize(w,h,ratio=1){
    if(w!==width||h!==height||ratio!==deviceRatio)frames.length=0
    width=w;height=h;deviceRatio=ratio||1
    base=budgetRenderScale(width,height,deviceRatio)
    current=fixed??Math.min(base,step??base)
    return current
  }
  function frame(ms,strokeActive=false){
    stroke=!!strokeActive
    if(fixed!=null)return current
    frames.push(ms)
    if(frames.length>FRAME_WINDOW)frames.shift()
    if(stroke||stepped||frames.length<MIN_FRAMES)return current
    const sorted=frames.slice().sort((a,b)=>a-b)
    const p95=sorted[Math.ceil(sorted.length*.95)-1]
    if(p95>SLOW_P95_MS){
      stepped=true
      step=current*STEP_DOWN
      current=Math.min(base,step)
    }
    return current
  }
  function status(){
    return {
      override:fixed,base,current,latched:stepped,step,stroke,width,height,
      drawnPixels:Math.round(width*height*current*current),
      pixelBudget:RENDER_PIXEL_BUDGET,slowP95Ms:SLOW_P95_MS,stepDown:STEP_DOWN
    }
  }
  return {resize,frame,status}
}
