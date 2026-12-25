import * as T from 'three'
import {tallVase} from './vase.js'

// Bo's rain cup: a small cup on a narrow foot, a gentle waist above the foot
// ring, a round belly and a flared open rim you can actually drink from.
// Twelve fine vertical flutes run down the wall like rain streaks.
// Same module contract as the vase: six strips plus the base cap make the
// seven closed solids, twelve paired joints and three views.
const RAIN_CUP_ROW={
  label:'Rain cup', noun:'cup', strips:6, width:7, length:16, baseCut:.10, wall:.0032, baseY:-.038,
  stops:[
    [0,0,0],        // centre of the floor
    [.08,.016,0],   // floor out to the foot ring
    [.16,.021,.002],// foot ring outer edge — the stable contact circle
    [.24,.023,.007],// top of the foot
    [.32,.020,.012],// narrow waist above the foot
    [.55,.031,.026],// round belly
    [.80,.037,.045],// body wall
    [.93,.044,.056],// rim begins to open
    [1,.048,.063]   // flared lip — usable rim
  ],
  cuts:{base:.030,baseFreq:2,basePhase:.3,wave:.024,waveFreq:9,wavePhase:3},
  flutes:{count:12,depth:.0016,start:.34},
  slots:[[-.1825,-.1419],[-.1343,-.0119],[-.0557,.1288],[.0332,-.1418],[.1734,-.1422],[.1504,.0707],[.085,.025]],
  angles:[35,-45,25,-30,40,-20,50], radius:.0023, tolerance:3.2, ovalX:1, ovalZ:1,
  gold:{width:1.875,relief:1.15,edgeStart:.72,edgeDark:.68,rimTint:.95,lip:0,foot:1},
  fracture:{seed:1113,cracks:5,forks:2,impactR:.55,impactDeg:150,baseDeg:25}
}

export function rainCup({Glaze,Clay}={}){
  return tallVase({Glaze,Clay,row:RAIN_CUP_ROW})
}
export {RAIN_CUP_ROW}
