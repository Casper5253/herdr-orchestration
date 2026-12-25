import {samplePattern} from './patterns.mjs'

export const SHELF_SIZE=1024

export function legacyShelfRGBA(id,size=SHELF_SIZE,seed=0,palette=''){
  if(!Number.isInteger(size)||size<2) throw new Error('shelf size must be an integer >= 2')
  const out=new Uint8Array(size*size*4)
  for(let py=0;py<size;py++){
    const nz=(py/(size-1)*2-1)*1.02
    for(let px=0;px<size;px++){
      const nx=(px/(size-1)*2-1)*1.02
      const rgb=samplePattern(id,nx,nz,palette?{seed,palette}:{seed})
      const o=(py*size+px)*4
      out[o]=rgb[0];out[o+1]=rgb[1];out[o+2]=rgb[2];out[o+3]=255
    }
  }
  return out
}

export async function shelfGlazeRGBA(pool,id,size=SHELF_SIZE,seed=0,onFallback,palette=''){
  try{
    if(!pool) throw new Error('no glaze pool')
    const buf=await pool.getOrRender(id,'corner',size,size,palette?{seed,palette}:{seed})
    if(!(buf instanceof Uint8Array)||buf.length!==size*size*4) throw new Error('unexpected glaze buffer')
    return buf
  }catch(err){
    if(typeof onFallback==='function') onFallback(err,id)
    return legacyShelfRGBA(id,size,seed,palette)
  }
}
