// Q-2650: per-id seed scan. For each id, scan candidate seed offsets, generate with
// the refined module logic, measure quality, keep the best. All candidates satisfy
// the bounded validation (else generation itself fails) — the search only optimizes.
import { spawnSync } from 'node:child_process'

const ids = process.argv.slice(2).map(Number)
const SCAN = parseInt(process.env.SCAN || '40', 10)
// objective: maximize minWidth; tiebreak sharpest corner larger, smaller max/min ratio
function better(a, b) {
  if (!b) return true
  if (a.minWidth !== b.minWidth) return a.minWidth > b.minWidth
  if (Math.abs(a.minCorner - b.minCorner) > 0.5) return a.minCorner > b.minCorner
  return a.ratio < b.ratio
}
const results = {}
for (const id of ids) {
  let best = null
  const base = (1000 + id * 131) >>> 0
  for (let off = 0; off <= SCAN; off++) {
    const seed = (base + off * 7919) >>> 0
    const r = spawnSync(process.execPath, ['-e', `
      import('./.artifacts/Q-2650/shards-refined.mjs').then((m) => {
        const L = m.breakLayout(${id}, ${seed})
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
        const ratio=Math.max(...areas)/Math.min(...areas)
        console.log(JSON.stringify({minWidth,minCorner,acute,ratio,smallArea:Math.min(...areas),salt:L.salt,pieces:L.pieces.length,seed:${seed},off:${off}}))
      }).catch(()=>process.exit(3))
    `], { timeout: 20000 })
    if (r.status !== 0) continue
    const m = JSON.parse(r.stdout.toString().trim())
    if (better(m, best)) best = m
  }
  results[id] = best
  console.error(`id${id}: best off=${best.off} w=${best.minWidth.toFixed(4)} corner=${best.minCorner.toFixed(1)} acute=${best.acute} ratio=${best.ratio.toFixed(1)} salt=${best.salt}`)
}
console.log('SEEDS ' + JSON.stringify(Object.fromEntries(Object.entries(results).map(([k, v]) => [k, v.off]))))
