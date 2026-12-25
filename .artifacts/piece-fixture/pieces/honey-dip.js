import {honeyGlazePixels,honeyGlazeTransform} from '../honey-glaze.js'

const amber=(row,size)=>honeyGlazePixels(row.glaze,size)

export default {
  route:'honey-dip', hash:'honey', order:20, flowers:false,
  paint:{outside:amber,inside:amber,bounds:honeyGlazeTransform},
  row:{
    label:'Honey dip', noun:'saucer', smoothShading:true, strips:8, width:9, length:16, baseCut:.12, wall:.0030, baseY:-.038,
    stops:[[0,0,0],[.12,.022,0],[.25,.036,.003],[.48,.052,.010],[.72,.060,.017],[1,.066,.022]],
    slots:[[-.161,.076],[-.145,-.005],[-.141,-.09],[-.046,-.114],[.047,-.114],[.138,-.087],[.148,-.004],[.149,.079],[0,.108]],
    angles:[-50,35,55,-25,40,-45,30,-35,60], radius:.0019, tolerance:2.5, ovalX:1.35, ovalZ:.82,
    cuts:{base:.042,baseFreq:3,basePhase:.45,wave:.028,waveFreq:7,wavePhase:4},
    gold:{width:1.25,relief:1,edgeStart:.72,edgeDark:.68,rimTint:.95,lip:0,foot:1},
    glaze:{base:'#f7e6bd',amber:'#d98929',tip:'#b8681a',name:'Amber runs on cream',rim:.78,runs:[[14,.40,.056],[58,.27,.050],[101,.36,.058],[146,.24,.048],[190,.42,.060],[236,.30,.050],[281,.38,.055],[326,.25,.049]]}
  },
}
