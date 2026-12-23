import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'
import { PATTERN_IDS } from './patterns.mjs'
const size = parseInt(process.argv[2] || '512', 10)
for (const mode of ['planar', 'cyl']) {
  const fn = mode === 'planar' ? renderPatternRGBA : renderPatternCylRGBA
  const times = []
  for (const id of PATTERN_IDS) {
    const t0 = performance.now()
    fn(id, size, size, { seed: 0 })
    times.push([id, Math.round(performance.now() - t0)])
  }
  console.log(mode, size, times.map(([i, t]) => `${i}:${t}ms`).join(' '), 'total', times.reduce((a, [, t]) => a + t, 0))
}
