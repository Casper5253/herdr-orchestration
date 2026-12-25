// The page uses Vite. Offline tests and the PNG baker run directly in Node.
async function nodePieces(){
  const dir=new URL('./pieces/',import.meta.url)
  const names=process.getBuiltinModule('fs').readdirSync(dir).filter(name=>name.endsWith('.js'))
  return Promise.all(names.map(async name=>(await import(/* @vite-ignore */ new URL(name,dir).href)).default))
}
const definitions=import.meta.env?.MODE
  ? Object.values(import.meta.glob('./pieces/*.js',{eager:true,import:'default'}))
  : await nodePieces()

const byKey=new Map()
export const PIECES=Object.freeze(definitions.map(def=>{
  const piece=Object.freeze({hash:def.route,label:def.row?.label,hardware:null,...def})
  for(const key of new Set([piece.hash,piece.route])){
    if(typeof key!=='string'||!/^[a-z][a-z0-9-]*$/.test(key)||byKey.has(key))throw Error('Invalid or duplicate piece key '+key)
    byKey.set(key,piece)
  }
  return piece
}).sort((a,b)=>a.order-b.order||a.route.localeCompare(b.route)))

export const findPiece=key=>byKey.get(key)

export async function buildPiece(piece,surface,model){
  if(piece.build)return piece.build(surface,model)
  const {tallVase}=await import('./vase.js')
  return tallVase({...surface,row:piece.route})
}

// The first block of image rows is the inside (high V after flipY).
// Reusing one painter on both faces keeps the original single image and UVs.
export function paintMap({paint,row}){
  const {size=1024,inside,outside}=paint
  function face(painter){
    const rgba=painter(row,size)
    if(rgba.length!==4*size*size)throw Error(row.label+' needs a square RGBA image per face')
    return rgba
  }
  const pixels=face(inside)
  if(inside===outside)return {pixels,width:size,height:size}
  const both=new Uint8ClampedArray(8*size*size)
  both.set(pixels)
  both.set(face(outside),4*size*size)
  return {pixels:both,width:size,height:2*size}
}

export function paintUV(paint,p,inside){
  const [u,v]=paint.projection(p,inside)
  return [u,paint.inside===paint.outside?v:(v+Number(inside))/2]
}
