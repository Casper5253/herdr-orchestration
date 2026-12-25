import {findPiece} from './pieces.js'

// A visit supplies a hash, visitor (id, name, knock, exit), wrapping,
// arrival line and optional small line, piece route and payment.
// A day also supplies the resolved offers and the chosen jobId.
async function nodeVisits(){
  const dir=new URL('./visits/',import.meta.url)
  const names=process.getBuiltinModule('fs').readdirSync(dir).filter(name=>name.endsWith('.js'))
  return Promise.all(names.map(async name=>(await import(/* @vite-ignore */ new URL(name,dir).href)).default))
}
const definitions=import.meta.env?.MODE
  ? Object.values(import.meta.glob('./visits/*.js',{eager:true,import:'default'}))
  : await nodeVisits()

const byHash=new Map()
export const VISITS=Object.freeze(definitions.map(def=>{
  if(!findPiece(def.piece))throw Error('Unknown visit piece '+def.piece)
  const visit=Object.freeze({...def,route:def.piece,label:def.visitor.name+'\u2019s visit'})
  for(const key of new Set([visit.hash,visit.day?.id].filter(Boolean))){
    if(!/^[a-z][a-z0-9-]*$/.test(key)||byHash.has(key)||findPiece(key))throw Error('Invalid or duplicate visit key '+key)
    byHash.set(key,visit)
  }
  return visit
}))

export function visitFromHash(hash){
  try{return byHash.get(decodeURIComponent(String(hash).replace(/^#/,'')))}
  catch{return undefined}
}
