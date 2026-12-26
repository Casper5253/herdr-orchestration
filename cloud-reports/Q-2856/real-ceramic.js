// real-ceramic.js — Q-2856: real ceramics in the workshop.
// One named export: applyCeramic. Called once per piece after the original
// glaze map is ready, exactly as:
//
//     surface.Glaze = applyCeramic(surface.Glaze, family, T)
//
// It returns a candidate glaze for the existing build: a handcrafted ceramic
// substrate (clearcoat depth, triplanar metric grain, rim thinning) carrying
// the piece's original painted decoration untouched on top.
//
// Integration notes for Astra:
// - ceramic.js must sit beside this file (same directory import).
// - The candidate is a MeshPhysicalMaterial; it is a drop-in replacement for
//   the glaze MeshStandardMaterial — same .map texture object, so UV
//   placement, repeat/offset bounds, wrap, orientation (flipY) and sRGB
//   colour space are all preserved by reference, not re-uploaded.
// - Colour: the original pigments rule. The candidate copies the source
//   glaze's own colour (white for painted pieces in the game's convention,
//   the glazed tint for unpainted ones) instead of the family tint, so the
//   decoration is never multiplied by the family colour. Family identity
//   reads through surface physics — gloss depth, matte grain, throwing
//   rings, pores, rim thinning — not through a colour wash.
// - Only the glaze material is returned changed; clay, gold, wood and every
//   other surface stay exactly as they are.
// - The ceramic substrate already patches onBeforeCompile. If the window
//   light needs to patch the same material, chain it with chainPatch from
//   ceramic.js so both patches survive (today a direct assignment would win
//   over the ceramic patch).

import {ceramicMaterial,ceramicTextures,chainPatch} from './ceramic.js'

export function applyCeramic(glaze,family,T,{seed=7}={}){
  if(!glaze||!glaze.isMaterial)throw Error('applyCeramic needs the existing glaze material')
  if(!T)throw Error('applyCeramic needs T (the three module)')
  const ceramic=ceramicMaterial(family,{seed,T})
  // mipmapped substrate textures: minified pieces alias mm-scale grain into
  // noise without them — the grain should read as glaze, not speckle
  for(const t of Object.values(ceramicTextures(family,seed,T)).filter(x=>x?.isTexture)){
    t.generateMipmaps=true
    t.minFilter=T.LinearMipmapLinearFilter
    t.magFilter=T.LinearFilter
    t.needsUpdate=true
  }
  // Original pigments on top of the new substrate: copy the source glaze's
  // colour as the game itself sets it (white over a painted map), never the
  // family tint — the decoration must not be multiplied by it.
  ceramic.color.copy(glaze.color)
  // The same texture object: UV placement, bounds (repeat/offset), wrap,
  // orientation and sRGB handling preserved by reference.
  ceramic.map=glaze.map??null
  // The ceramic families bring their own metric normal and roughness fields;
  // the shared bump picture and the uniform roughness of the old substrate
  // are intentionally not carried over.
  ceramic.metalness=glaze.metalness??0

  // Q-2871 tuning pass — local to the tuned material only. The ceramic shader
  // assigns roughnessFactor from rT; this chained patch rescales rT per family
  // after the ceramic patch has run, without touching ceramic.js, the shared
  // cached textures or any other material.
  // tenmoku: raise effective roughness (mean .16 -> .30) and cut the coat, so
  //   the caddy reads as deep tenmoku glass rather than a mirror, paint clear.
  // porcelain: compress variation toward the same mean (sd .011 -> .003) so
  //   the dish glaze stops mottling while staying glossy porcelain.
  // stoneware and the rest pass through unchanged.
  const tune={
    tenmoku:{scale:.5,lift:.22,clearcoat:.5,clearcoatRoughness:.3},
    porcelain:{scale:.25,lift:.105},
  }[family]
  if(tune){
    chainPatch(ceramic,shader=>{
      shader.fragmentShader=shader.fragmentShader.replace(
        'float rT=(rX*tw.x+rY*tw.y+rZ*tw.z).r;',
        'float rT=((rX*tw.x+rY*tw.y+rZ*tw.z).r*'+tune.scale+'+'+tune.lift+');')
    })
    if(tune.clearcoat!==undefined){
      ceramic.clearcoat=tune.clearcoat
      ceramic.clearcoatRoughness=tune.clearcoatRoughness
    }
  }
  return ceramic
}
