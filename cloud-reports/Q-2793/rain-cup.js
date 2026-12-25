import * as T from 'three'
import {tallVase,PIECE_ROWS} from './vase.js'

// Bo's rain cup — correction round 1 (Astra sheet 060ed5d6, definitive).
// Overlay on the vase row per the sheet: only the sheet keys are replaced,
// everything else (strips 6, cuts, slots, angles, wall, oval) is inherited.
// 76 mm mouth x 95 mm tall yunomi: broad heel, nearly parallel walls,
// level round rim (width 10 x strips 6 = 60 segments around), soft shallow
// flutes fading below the lip, bare clay foot, storm-blue-over-mist glaze
// with cream rain streaks and one dry thumb patch.
const SHEET={
  label:'Rain cup', noun:'cup', width:10, length:24,
  baseCut:.1, baseY:-.047,
  stops:[[0,0,0],[.1,.024,0],[.15,.027,.001],[.21,.032,.006],[.3,.034,.016],[.7,.036,.061],[.95,.0365,.089],[1,.038,.094]],
  smoothShading:true, fracture:{},
  radius:.0027, tolerance:4,
  gold:{width:1.15, lip:0, foot:1}
}
const RAIN_CUP_ROW={
  ...PIECE_ROWS.vase,
  ...SHEET,
  // soft shallow flutes, present from mid-wall and fading in below the lip
  flutes:{count:14, depth:.0009, start:.42}
}

// Glaze spec for honeyGlazePixels: mist base, storm blue pooling over the
// wall, cream-tipped rain streaks — three long down the front, one short —
// a thumb-wide dry patch left free of runs opposite the front.
export const RAIN_CUP_GLAZE={
  base:'#365D73', amber:'#F2E8C9', tip:'#C4D8D5', name:'Storm blue rain on mist', rim:.965,
  runs:[[52,.62,.066],[100,.68,.072],[148,.60,.062],[118,.34,.058]]
}

export function rainCup({Glaze,Clay}={}){
  return tallVase({Glaze,Clay,row:RAIN_CUP_ROW})
}
export {RAIN_CUP_ROW}
