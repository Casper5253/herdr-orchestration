import * as T from 'three'
// The workshop as the pieces see it: dark timber, one paper window, a warm wall opposite, a dim ceiling.
// Values are linear light. The window is the key, two narrow strips shape the highlights as in product photography.
export function workshop({window=[9,9.6,10.2],wall=[1.25,.86,.52],wood=[.105,.068,.045],lamp=[0,0,0],strip=1,fill=1,bench=[.95,.60,.33]}={}){
  const room=new T.Scene();room.background=new T.Color(...wood)
  const card=(x,y,z,w,h,rgb,k=1)=>{const m=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({color:new T.Color(...rgb.map(v=>v*k)),side:T.DoubleSide}));m.position.set(x,y,z);m.lookAt(0,0,0);room.add(m);return m}
  const flat=(x,y,z,w,h,rgb,k=1)=>{const m=card(x,y,z,w,h,rgb,k);m.rotation.set(-Math.PI/2,0,0);return m}
  const cols=4,rows=3 // panes with dark bars between them, so a reflection reads as a window
  for(let i=0;i<cols;i++)for(let j=0;j<rows;j++)card(-3,.75+j*.82,(i-1.5)*.78,.68,.72,window,.75+.25*j/(rows-1))
  card(3.4,1.1,.4,3.2,2.2,wall)
  card(0,3.6,0,5,5,[.34,.26,.19])
  card(.4,2.5,-3.1,.34,2.6,[8,6.4,4.6],strip)
  card(2.2,2.4,2.4,.22,2.2,[4.2,3.1,2.1],strip)
  // The bench itself: sunlit planks around a darker cloth. Upright walls mirror this, seen from above.
  for(let i=0;i<9;i++)flat((i-4)*.62,-1.2,.2,.56,6.4,bench,[.55,1,.72,1.25,.62,1.1,.8,1.3,.6][i])
  flat(0,-1.19,-.2,1.5,1.3,[.10,.14,.16])
  // Reflector cards low in front, as a product photographer sets them: they keep gold alive on the shaded side.
  card(-.9,-.25,3,1.1,1.5,[3.4,2.5,1.6],fill);card(.75,.05,3.1,.5,1.9,[4.6,3.4,2.2],fill);card(2.6,-.3,1.7,.8,1.3,[2.2,1.55,.95],fill)
  if(lamp[0])card(1.1,1.7,-.7,.5,.5,lamp)
  return room
}
