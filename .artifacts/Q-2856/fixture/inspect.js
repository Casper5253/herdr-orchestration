import {Quaternion, Vector3} from 'three'

export function inspect(canvas, pivot, camera, base, center, locked = () => false, turning = () => true) {
  const pointers = new Map()
  const target = new Quaternion()
  const axis = new Vector3()
  const turn = new Quaternion()
  let zoom = 1, lift = 0, held = false
  const magnify = ratio => zoom = Math.min(1.85, Math.max(.78,zoom * ratio))
  const span = () => {
    const [a,b] = pointers.values()
    return Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)
  }
  canvas.onpointerdown = e => {
    if (locked()) return
    framing=false
    canvas.setPointerCapture(e.pointerId)
    pointers.set(e.pointerId,e)
  }
  canvas.onpointermove = e => {
    if (locked()) {
      pointers.delete(e.pointerId)
      return
    }
    const last = pointers.get(e.pointerId)
    if (!last) return
    const pinch = pointers.size === 2 && span()
    pointers.set(e.pointerId,e)
    if (pinch) return magnify(span()/pinch || 1)
    if (!turning()) return
    const dx=e.clientX-last.clientX, dy=e.clientY-last.clientY
    const angle = Math.hypot(dx,dy)*5/Math.min(innerWidth,innerHeight)
    axis.set(dy,dx,0).normalize().applyQuaternion(camera.quaternion)
    target.premultiply(turn.setFromAxisAngle(axis,angle)).normalize()
  }
  canvas.onlostpointercapture = canvas.onpointercancel = canvas.onpointerup = e => pointers.delete(e.pointerId)
  canvas.onwheel = e => {
    e.preventDefault()
    if (locked()) return
    magnify(Math.exp(-e.deltaY*(e.deltaMode ? .024 : .0014)))
  }
  window.onkeydown = e => { if(e.code==='Space') held=true }
  window.onkeyup = e => { if(e.code==='Space') held=false }
  window.onblur = () => { held=false; pointers.clear() }
  canvas.ondblclick = () => { target.identity(); zoom=1 }
  const rest = camera.position.y
  let framing=false
  function update(dt){
    const smooth = rate => 1-Math.exp(-dt*rate)
    pivot.quaternion.slerp(target,smooth(framing?4:22))
    lift += (Number(held || pointers.size>1 || pointers.size>0&&turning())-lift)*smooth(10)
    camera.zoom += (zoom*(1+.035*lift)-camera.zoom)*smooth(framing?4:12)
    camera.updateProjectionMatrix()
    const bottom = base(pivot.quaternion)
    pivot.position.y = bottom+.021*lift
    camera.position.y = rest+pivot.position.y-center.y
    return lift
  }
  update.look=(q,z)=>{target.copy(q);zoom=z;framing=true}
  update.setZoom=z=>{zoom=z;framing=true}
  update.spin=angle=>target.multiply(turn.setFromAxisAngle(axis.set(0,1,0),angle))
  return update
}
