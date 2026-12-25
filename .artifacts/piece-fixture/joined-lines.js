function point(value){
  if(Array.isArray(value))return value.slice(0,3)
  if(value?.p)return point(value.p)
  return [value.x,value.y,value.z]
}
function distance(a,b){
  return Math.hypot(a[0]-b[0],a[1]-b[1],a[2]-b[2])
}
function routeLength(points){
  let length=0
  for(let i=1;i<points.length;i++)length+=distance(points[i-1],points[i])
  return length
}
function longestSimplePath(edges){
  const byNode=new Map()
  for(const edge of edges){
    for(const node of [edge.from,edge.to]){
      if(!byNode.has(node))byNode.set(node,[])
      byNode.get(node).push(edge)
    }
  }
  let best={length:0,path:[]}
  function visit(node,seenNodes,seenRoutes,length,path){
    if(length>best.length)best={length,path:path.map(step=>({...step}))}
    for(const edge of byNode.get(node)??[]){
      if(seenRoutes.has(edge.route))continue
      const next=edge.from===node?edge.to:edge.from
      if(next===node||seenNodes.has(next))continue
      seenNodes.add(next)
      seenRoutes.add(edge.route)
      path.push({route:edge.route,from:node,to:next,length:edge.length,direction:edge.from===node?1:-1})
      visit(next,seenNodes,seenRoutes,length+edge.length,path)
      path.pop()
      seenRoutes.delete(edge.route)
      seenNodes.delete(next)
    }
  }
  for(const node of byNode.keys())visit(node,new Set([node]),new Set(),0,[])
  return best
}
function orderBranches(group,mainRoutes,mainNodes){
  const branchEdges=group.filter(edge=>!mainRoutes.has(edge.route))
  const byNode=new Map()
  for(const edge of branchEdges){
    for(const node of [edge.from,edge.to]){
      if(!byNode.has(node))byNode.set(node,[])
      byNode.get(node).push(edge)
    }
  }
  const branches=[],seen=new Set(),queue=[...mainNodes].map(node=>({node,depth:-1,parentRoute:null}))
  for(let head=0;head<queue.length;head++){
    const {node,depth,parentRoute}=queue[head]
    for(const edge of byNode.get(node)??[]){
      if(seen.has(edge.route))continue
      seen.add(edge.route)
      const next=edge.from===node?edge.to:edge.from
      branches.push({
        route:edge.route,
        id:edge.id,
        junction:node,
        outwardFrom:node,
        attached:true,
        depth:depth+1,
        parentRoute,
      })
      queue.push({node:next,depth:depth+1,parentRoute:edge.route})
    }
  }
  for(const edge of branchEdges)if(!seen.has(edge.route))branches.push({
    route:edge.route,
    id:edge.id,
    junction:null,
    outwardFrom:null,
    attached:false,
    depth:null,
    parentRoute:null,
  })
  return branches
}
export function joinCrackRoutes(input,{tolerance=.0045}={}){
  const routes=input.map((route,index)=>{
    const points=route.points.map(point)
    if(points.length<2)throw new Error('joined line route '+index+' needs at least two points')
    return {...route,index,points,length:routeLength(points)}
  })
  const ends=[]
  for(const route of routes){
    ends.push({route:route.index,end:'start',at:route.points[0]})
    ends.push({route:route.index,end:'end',at:route.points.at(-1)})
  }
  const parent=ends.map((_,i)=>i)
  const find=x=>parent[x]===x?x:parent[x]=find(parent[x])
  const union=(a,b)=>{a=find(a);b=find(b);if(a!==b)parent[b]=a}
  for(let i=0;i<ends.length;i++)for(let j=i+1;j<ends.length;j++)if(distance(ends[i].at,ends[j].at)<=tolerance)union(i,j)
  const clusters=new Map()
  ends.forEach((end,i)=>{
    const key=find(i)
    if(!clusters.has(key))clusters.set(key,[])
    clusters.get(key).push(end)
  })
  const nodeIds=new Map(),nodes=[],connectors=[]
  for(const cluster of clusters.values()){
    const id=nodes.length
    const at=[0,0,0]
    for(const end of cluster){
      at[0]+=end.at[0];at[1]+=end.at[1];at[2]+=end.at[2]
      nodeIds.set(end.route+':'+end.end,id)
    }
    const centre=at.map(v=>v/cluster.length)
    const nodeEnds=cluster.map(({route,end,at:pointAt})=>({route,end,point:pointAt,gap:distance(pointAt,centre)}))
    let gap=0
    for(let i=0;i<cluster.length;i++)for(let j=i+1;j<cluster.length;j++)gap=Math.max(gap,distance(cluster[i].at,cluster[j].at))
    nodes.push({id,at:centre,ends:nodeEnds})
    if(cluster.length>1)connectors.push({node:id,at:centre,ends:nodeEnds,gap})
  }
  const edges=routes.map(route=>({
    route:route.index,
    id:route.id??route.name??route.index,
    length:route.length,
    from:nodeIds.get(route.index+':start'),
    to:nodeIds.get(route.index+':end'),
  }))
  const routeParent=routes.map((_,i)=>i)
  const findRoute=x=>routeParent[x]===x?x:routeParent[x]=findRoute(routeParent[x])
  const unionRoute=(a,b)=>{a=findRoute(a);b=findRoute(b);if(a!==b)routeParent[b]=a}
  for(const node of nodes){
    const attached=[...new Set(node.ends.map(end=>end.route))]
    for(let i=1;i<attached.length;i++)unionRoute(attached[0],attached[i])
  }
  const groups=new Map()
  for(const edge of edges){
    const key=findRoute(edge.route)
    if(!groups.has(key))groups.set(key,[])
    groups.get(key).push(edge)
  }
  const lines=[...groups.values()].map((group,index)=>{
    const longest=longestSimplePath(group)
    const mainRoutes=new Set(longest.path.map(step=>step.route))
    const mainNodes=new Set(longest.path.flatMap(step=>[step.from,step.to]))
    return {
      id:index,
      routeIds:group.map(edge=>edge.route),
      edgeCount:group.length,
      longest,
      endpoints:longest.path.length?[longest.path[0].from,longest.path.at(-1).to]:[],
      branches:orderBranches(group,mainRoutes,mainNodes),
    }
  })
  return {nodes,edges,lines,connectors,tolerance}
}
