// Q-2605 shared raster core — single source of pixel-centre math and the
// row-band render loop, reused by the browser worker, the in-page sequential
// fallback and the Node test shim. No environment-specific APIs here.
//
// Coordinate contract (identical to glaze-raster.mjs, byte-parity required):
//   planar:      x = ((i + 0.5) / width) * 2.04 - 1.02
//                z = ((j + 0.5) / height) * 2.04 - 1.02   (row 0 = texture top)
//   cylindrical: azimuth = (i + 0.5) / width
//                height01 = 1 - (j + 0.5) / height       (row 0 = vessel top)

import { samplePattern, samplePatternCyl } from './patterns.mjs'

// Renders rows [rowStart, rowEnd) into out at byte offset outOffset (in
// bytes, row-major RGBA, out must cover at least (rowEnd-rowStart)*width*4
// bytes from outOffset). Returns nothing; pixels are exact sampler output,
// alpha always 255.
export function renderBandInto(id, width, height, options, mode, rowStart, rowEnd, out, outOffset = 0) {
  if (mode === 'corner' && (!Number.isInteger(width) || width < 2 || !Number.isInteger(height) || height < 2))
    throw new Error('corner mode requires integer width and height >= 2')
  const sample = mode === 'cyl' ? samplePatternCyl : samplePattern
  const corner = mode === 'corner'
  for (let j = rowStart; j < rowEnd; j++) {
    const zc = corner ? (j / (height - 1) * 2 - 1) * 1.02 : mode === 'cyl' ? 1 - (j + 0.5) / height : ((j + 0.5) / height) * 2.04 - 1.02
    let o = outOffset + (j - rowStart) * width * 4
    for (let i = 0; i < width; i++, o += 4) {
      const xc = corner ? (i / (width - 1) * 2 - 1) * 1.02 : mode === 'cyl' ? (i + 0.5) / width : ((i + 0.5) / width) * 2.04 - 1.02
      const rgb = sample(id, xc, zc, options)
      out[o] = rgb[0]; out[o + 1] = rgb[1]; out[o + 2] = rgb[2]; out[o + 3] = 255
    }
  }
}

export function validateDims(width, height) {
  if (!Number.isInteger(width) || width < 1 || !Number.isInteger(height) || height < 1) {
    throw new Error('width and height must be positive integers')
  }
}

// Canonical cache key for rendered textures: (id, mode, width, height, seed, palette).
export function glazeCacheKey(id, mode, width, height, seed = 0, palette = '') {
  const n = typeof id === 'string' ? parseInt(id, 10) : id
  return `${n}|${mode}|${width}x${height}|s${seed | 0}|p${palette || '-'}`
}
