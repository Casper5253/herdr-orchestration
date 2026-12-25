import {joinCrackRoutes} from './joined-lines.js'

export function paintLines(routes){
  const graph=joinCrackRoutes(routes.map(({route},index)=>({id:index,points:route.map(cell=>cell.p)})))
  return graph.lines.map(line=>{
    const main=[],distances=[],nodeIndexes=new Map()
    const mark=(node,index)=>{
      if(!nodeIndexes.has(node))nodeIndexes.set(node,[])
      const indexes=nodeIndexes.get(node)
      if(!indexes.includes(index))indexes.push(index)
    }
    let length=0
    for(const step of line.longest.path){
      const source=routes[step.route].route
      const ordered=step.direction>0?source:source.slice().reverse()
      mark(step.from,main.length)
      for(const cell of ordered){
        if(main.length)length+=cell.p.distanceTo(main.at(-1).p)
        main.push(cell)
        distances.push(length)
      }
      mark(step.to,main.length-1)
    }
    const branches=line.branches.map(branch=>{
      const edge=graph.edges[branch.route]
      const source=routes[branch.route].route
      const cells=(branch.junction==null||edge.from===branch.junction?source:source.slice().reverse()).slice()
      const branchDistances=[0]
      let branchLength=0
      for(let i=1;i<cells.length;i++){
        branchLength+=cells[i].p.distanceTo(cells[i-1].p)
        branchDistances.push(branchLength)
      }
      return {...branch,cells,distances:branchDistances,length:branchLength,junctionIndexes:nodeIndexes.get(branch.junction)??[]}
    }).sort((a,b)=>(a.depth??99)-(b.depth??99))
    return {id:line.id,graphLine:line,graph,main,distances,length,branches,nodeIndexes,routeIds:line.routeIds}
  })
}

export function flowLineBranches(lines,now,speed=.048){
  let changed=false
  for(const line of lines){
    for(const branch of line.branches){
      if(branch.start==null){
        let ready=false
        if(branch.parentRoute==null)ready=branch.junctionIndexes.some(index=>line.main[index]?.wet!=null)
        else{
          const parent=line.branches.find(other=>other.route===branch.parentRoute)
          ready=parent?.cells.at(-1)?.wet!=null
        }
        if(ready)branch.start=now
      }
      if(branch.start==null)continue
      const reach=(now-branch.start)/1000*speed
      for(let i=0;i<branch.cells.length;i++){
        const cell=branch.cells[i]
        if(cell.wet==null&&branch.distances[i]<=reach){cell.wet=now;changed=true}
      }
    }
  }
  return changed
}

export function flowLineBranchGold(lines,now,speed=.048){
  let changed=false
  for(const line of lines){
    for(const branch of line.branches){
      if(branch.goldStart==null){
        let source=null
        if(branch.parentRoute==null){
          for(const index of branch.junctionIndexes){
            const cell=line.main[index]
            if(cell?.gold){source=cell;break}
          }
        }else{
          const parent=line.branches.find(other=>other.route===branch.parentRoute)
          if(parent?.cells.at(-1)?.gold)source=parent.cells.at(-1)
        }
        if(source){branch.goldStart=now;branch.goldQuality=source.gold===2?2:3}
      }
      if(branch.goldStart==null)continue
      const reach=(now-branch.goldStart)/1000*speed
      for(let i=0;i<branch.cells.length;i++){
        const cell=branch.cells[i]
        if(!cell.gold&&branch.distances[i]<=reach){cell.gold=branch.goldQuality??3;changed=true}
      }
    }
  }
  return changed
}
