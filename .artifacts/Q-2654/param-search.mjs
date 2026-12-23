// Q-2654 controlled parameter comparison.
// Same repinned seeds for every combo (controlled experiment: only params vary).
// Grid documented in REPORT: rImpact distribution x fan coefficient x junction spacing.
import { spawnSync } from 'node:child_process'
import { writeFileSync } from 'node:fs'

const ids = process.argv.slice(2).map(Number)
const RVARS = {
  central: { rBase: 0.3, rSpread: 0.3, rIdx: 0.02 },
  default: { rBase: 0.42, rSpread: 0.33, rIdx: 0.02 },
  rim: { rBase: 0.55, rSpread: 0.3, rIdx: 0.02 },
}
const FANS = [1.2, 1.7, 2.3]
const JSPACES = [0.04, 0.055, 0.08]
const combos = []
for (const [rname, rv] of Object.entries(RVARS))
  for (const fan of FANS)
    for (const jspace of JSPACES)
      combos.push({ rname, fan, jspace, params: Object.assign({}, rv, { fan, jspace }) })

const out = {}
for (const id of ids) {
  const rows = []
  for (const c of combos) {
    const r = spawnSync(process.execPath, ['-e', `
      import('/home/ubuntu/repos/herdr-orchestration/.artifacts/Q-2654/shards-param.mjs').then((m) => {
        const P = ${JSON.stringify(c.params)}
        const L = m.breakLayout(${id}, undefined, P)
        function area(p){let a=0;for(let i=0;i<p.length;i++){const u=p[i],v=p[(i+1)%p.length];a+=u[0]*v[1]-v[0]*u[1]}return a/2}
        function per(p){let s=0;for(let i=0;i<p.length;i++){const u=p[i],v=p[(i+1)%p.length];s+=Math.hypot(v[0]-u[0],v[1]-u[1])}return s}
        let minWidth=Infinity,minCorner=180,acute=0
        const areas=[]
        for (const poly of L.pieces) {
          const a=Math.abs(area(poly)); areas.push(a)
          const w=2*a/per(poly); if(w<minWidth)minWidth=w
          for (let i=0;i<poly.length;i++){
            const p=poly[i],q=poly[(i+1)%poly.length],o=poly[(i-1+poly.length)%poly.length]
            const v1=[o[0]-p[0],o[1]-p[1]],v2=[q[0]-p[0],q[1]-p[1]]
            const l1=Math.hypot(...v1),l2=Math.hypot(...v2)
            if(l1<1e-9||l2<1e-9)continue
            const cosA=(v1[0]*v2[0]+v1[1]*v2[1])/(l1*l2)
            const ang=Math.acos(Math.max(-1,Math.min(1,cosA)))
            const cross=v1[0]*v2[1]-v1[1]*v2[0]
            if(cross<0){const deg=ang*180/Math.PI;if(deg<minCorner)minCorner=deg;if(deg<15)acute++}
          }
        }
        console.log(JSON.stringify({ok:true,minWidth,minCorner,acute,ratio:Math.max(...areas)/Math.min(...areas),smallArea:Math.min(...areas),salt:L.salt,pieces:L.pieces.length}))
      }).catch((e)=>{console.log(JSON.stringify({ok:false,err:String(e.message||e).slice(0,40)}))})
    `], { timeout: 30000, killSignal: 'SIGKILL' })
    let m = { ok: false, err: 'timeout' }
    try { m = JSON.parse(r.stdout.toString().trim()) } catch {}
    rows.push({ combo: c.rname + '/fan' + c.fan + '/js' + c.jspace, ...m })
  }
  out[id] = rows
  const feas = rows.filter((r) => r.ok).length
  console.error(`id${id}: feasible ${feas}/${rows.length}`)
}
writeFileSync('/tmp/param-grid-' + ids.join('-') + '.json', JSON.stringify(out))
console.log('GRIDDONE ' + ids.join(','))
