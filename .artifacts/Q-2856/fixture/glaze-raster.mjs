// Q-2599 RGBA raster adapter — pure Node, no DOM, no Three.js.
//
// Renders the existing pure samplers into packed RGBA byte buffers ready for
// a browser Canvas `ImageData` upload:
//
//   import { renderPatternRGBA, renderPatternCylRGBA } from './glaze-raster.mjs'
//   const buf = renderPatternRGBA(2, 256, 256, { seed: 0 })
//   const imageData = new ImageData(new Uint8ClampedArray(buf.buffer), 256, 256)
//   ctx.putImageData(imageData, 0, 0)
//
// (buf is a Uint8Array view over a fresh ArrayBuffer of exactly
// width*height*4 bytes — copy it into the Uint8ClampedArray ImageData needs,
// or construct with `new Uint8ClampedArray(buf)` which copies.)
//
// Pixel-centre coordinates and orientation
// ----------------------------------------
// PLANAR (renderPatternRGBA): pixel (i, j) — column i, row j, row 0 at the
// TOP of the texture as in Canvas/ImageData — samples the planar glaze at the
// pixel CENTRE:
//     x = ((i + 0.5) / width)  * 2.04 - 1.02
//     z = ((j + 0.5) / height) * 2.04 - 1.02
// i.e. x/z span the open interval (-1.02, 1.02), and increasing z runs
// DOWNWARD in texture space, matching the honeyGlaze upper-left orientation
// (v = .35 + z * 2.32 on the game's 1024 canvas).
//
// CYLINDRICAL (renderPatternCylRGBA): pixel (i, j) samples at the centre:
//     azimuth = (i + 0.5) / width    (0..1 around the vessel, wraps cleanly)
//     height  = 1 - (j + 0.5) / height  (row 0 = vessel TOP, height 1;
//                                        bottom row = vessel bottom, height 0)
//
// API
// ---
// renderPatternRGBA(id, width, height, options)  — planar mode
// renderPatternCylRGBA(id, width, height, options) — cylindrical mode
//   id:      any of the twelve pattern ids (number or zero-padded string)
//   width/height: positive integers, any aspect
//   options: passed through unchanged to the underlying sampler —
//            options.seed (integer, default 0), options.palette ('a'|'b',
//            gold-camouflage variants for ids 17/26 only)
//
// Output format: Uint8Array of length width*height*4, row-major, bytes per
// pixel [R, G, B, A] with A always 255 (fully opaque glaze), channels 0..255
// exactly as produced by the pure samplers.
//
// The adapter adds no resampling, filtering or color management of its own:
// every output pixel is bit-exactly the corresponding direct sampler call at
// the pixel-centre coordinates documented above (verified in tests).

import { samplePattern, samplePatternCyl } from './patterns.mjs'

export function renderPatternRGBA(id, width, height, options = {}) {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1)
    throw new Error('width/height must be positive integers')
  const out = new Uint8Array(width * height * 4)
  for (let j = 0; j < height; j++) {
    const z = ((j + 0.5) / height) * 2.04 - 1.02
    let o = j * width * 4
    for (let i = 0; i < width; i++) {
      const x = ((i + 0.5) / width) * 2.04 - 1.02
      const c = samplePattern(id, x, z, options)
      out[o] = c[0]; out[o + 1] = c[1]; out[o + 2] = c[2]; out[o + 3] = 255
      o += 4
    }
  }
  return out
}

export function renderPatternCylRGBA(id, width, height, options = {}) {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1)
    throw new Error('width/height must be positive integers')
  const out = new Uint8Array(width * height * 4)
  for (let j = 0; j < height; j++) {
    const hgt = 1 - (j + 0.5) / height
    let o = j * width * 4
    for (let i = 0; i < width; i++) {
      const az = (i + 0.5) / width
      const c = samplePatternCyl(id, az, hgt, options)
      out[o] = c[0]; out[o + 1] = c[1]; out[o + 2] = c[2]; out[o + 3] = 255
      o += 4
    }
  }
  return out
}
