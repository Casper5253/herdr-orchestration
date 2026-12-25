import * as T from 'three'

const V=T.Vector3
const petals=8, width=14, length=26
const sector=Math.PI*2/petals
const slots=[
  [-.161,.076],[-.145,-.005],[-.141,-.09],[-.046,-.114],
  [.047,-.114],[.138,-.087],[.148,-.004],[.149,.079],[0,.108]
]
const angles=[-50,35,55,-25,40,-45,30,-35,60]

function surface(a,r){
  const scallop=1-.065*Math.cos(petals*a)+.012*Math.sin(3*a)
  const t=Math.max(0,(r-.33)/.67)
  return new V(.087*r*scallop*Math.sin(a),-.010+.021*t*t*(1.55-.55*t),.069*r*scallop*Math.cos(a))
}

function sample(column,row){
  const sectorIndex=Math.floor(column/width)
  const f=column%width/width,t=row/length
  const cut=i=>{
    const a=sector*i
    return a+.052*Math.sin(3*a+.4)*(1-t)+.058*Math.sin(Math.PI*t)*Math.sin(11*t+3*a)
      +.014*Math.sin(29*t+5*a)*Math.sin(Math.PI*t)
  }
  const a=T.MathUtils.lerp(cut(sectorIndex),cut(sectorIndex+1),f)
  const r=T.MathUtils.lerp(.36+.037*Math.sin(3*a+.2)+.016*Math.cos(11*a),1,t)
  const p=surface(a,r)
  const da=surface(a+.0001,r).sub(surface(a-.0001,r))
  const dr=surface(a,r+.0001).sub(surface(a,r-.0001))
  const n=dr.cross(da).normalize()
  const top={p,n}
  const bottom={p:p.clone().sub(new V(0,.004,0)),n:n.clone().negate()}
  const rim=[]
  if(row===length){
    const outward=da.cross(new V(0,1,0)).normalize()
    for(const angle of [Math.PI/4,Math.PI/2,3*Math.PI/4]){
      const normal=outward.clone().multiplyScalar(Math.sin(angle))
      normal.y=Math.cos(angle)
      rim.push({p:p.clone().sub(new V(0,.002,0)).addScaledVector(normal,.002),n:normal})
    }
  }
  return {top,bottom,rim}
}

function shard(id,materials){
  const positions=[],normals=[],uv=[],outline=[]
  let clayStart
  function triangle(a,b,c,clay=false){
    const normal=clay?b.p.clone().sub(a.p).cross(c.p.clone().sub(a.p)).normalize():null
    if(clay)clayStart??=positions.length/3
    for(const v of [a,b,c]){
      const {x,y,z}=v.p
      positions.push(x,y,z)
      normals.push(...(normal??v.n).toArray())
      if(clay)uv.push((x+z)*9,y*32)
      else uv.push(.27+x*2.35,.32+z*2.32)
    }
  }
  function quad(a,b,c,d,clay=false){
    triangle(a,b,c,clay)
    triangle(a,c,d,clay)
  }
  function edge(a,b){
    outline.push(a.top.p)
    quad(a.top,b.top,b.bottom,a.bottom,true)
  }
  function build(){
    const g=new T.BufferGeometry()
    g.setAttribute('position',new T.Float32BufferAttribute(positions,3))
    g.setAttribute('normal',new T.Float32BufferAttribute(normals,3))
    g.setAttribute('uv',new T.Float32BufferAttribute(uv,2))
    g.addGroup(0,clayStart,0)
    g.addGroup(clayStart,g.attributes.position.count-clayStart,1)
    g.computeBoundingBox()
    const mesh=new T.Mesh(g,materials)
    mesh.name='Shard_'+String(id).padStart(2,'0')
    mesh.castShadow=mesh.receiveShadow=true
    g.boundingBox.getCenter(mesh.position)
    g.translate(-mesh.position.x,-mesh.position.y,-mesh.position.z)
    return mesh
  }
  return {triangle,quad,edge,build,outline}
}

const lip=c=>[c.top,...c.rim,c.bottom]
function petal(part,rows){
  const inner=rows[0],outer=rows.at(-1)
  for(let j=0;j<width;j++){
    for(let k=0;k<length;k++){
      const a=rows[k][j],b=rows[k+1][j],c=rows[k+1][j+1],d=rows[k][j+1]
      part.quad(a.top,b.top,c.top,d.top)
      part.quad(d.bottom,c.bottom,b.bottom,a.bottom)
    }
    const a=lip(outer[j]),b=lip(outer[j+1])
    for(let k=1;k<a.length;k++)part.quad(a[k-1],a[k],b[k],b[k-1])
  }
  for(let j=0;j<width;j++)part.edge(inner[j],inner[j+1])
  for(let k=0;k<length;k++)part.edge(rows[k][width],rows[k+1][width])
  for(let j=width;j>0;j--)part.outline.push(outer[j].top.p)
  for(let k=length;k>0;k--)part.edge(rows[k][0],rows[k-1][0])
  for(const j of [0,width]){
    const end=lip(outer[j])
    if(j===0)end.reverse()
    for(let k=2;k<end.length;k++)part.triangle(end[0],end[k-1],end[k],true)
  }
}

function medallion(part,ring){
  const top={p:new V(0,-.010,0),n:new V(0,1,0)}
  const bottom={p:new V(0,-.014,0),n:new V(0,-1,0)}
  for(const [j,a] of ring.entries()){
    const b=ring[(j+1)%ring.length]
    part.triangle(top,a.top,b.top)
    part.triangle(bottom,b.bottom,a.bottom)
  }
  for(let j=ring.length;j>0;j--)part.edge(ring[j%ring.length],ring[j-1])
}

export function plumDish({Glaze,Clay}){
  const bowl=new T.Group(),outlines=[],lines=[]
  const views=Array.from({length:petals/2},(_,i)=>({yaw:i*45,inside:true,cuts:[]}))
  const grid=Array.from({length:length+1},(_,k)=>
    Array.from({length:width*petals},(_,j)=>sample(j,k)))
  function seam(i,pair,path){
    const index=lines.length
    const front=path.map(c=>c.top)
    const back=path.map(c=>c.bottom)
    if(path[0].rim.length)back.unshift(path[0].top,...path[0].rim)
    lines.push(front,back)
    views[i%views.length].cuts.push([pair,index,0,front.length-1,index+1])
  }
  for(let i=0;i<petals;i++){
    const rows=grid.map(row=>Array.from({length:width+1},(_,j)=>row[(i*width+j)%row.length]))
    const part=shard(i+1,[Glaze,Clay])
    petal(part,rows)
    bowl.add(part.build())
    outlines.push(part.outline)
    seam(i,(i||petals)*10+i+1,rows.map(row=>row[0]).reverse())
    seam(i,(i+1)*10+9,rows[0].slice().reverse())
  }
  const centre=shard(9,[Glaze,Clay])
  medallion(centre,grid[0])
  bowl.add(centre.build())
  outlines.push(centre.outline)
  const reveal={pitch:-.14,href:'?piece=plum',label:'Mend the plum dish again'}
  return {bowl,seams:{lines,views,reveal},fit:{slots,angles,outlines,radius:.0019,tolerance:2.5}}
}
