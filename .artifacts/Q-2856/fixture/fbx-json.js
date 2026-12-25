import {parsePackedPiece} from './packed-piece.js'

export function bytesFromBase64(data){
  if(Uint8Array.fromBase64)return Uint8Array.fromBase64(data).buffer
  const binary=atob(data)
  const bytes=new Uint8Array(binary.length)
  for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i)
  return bytes.buffer
}

export async function loadPackedFbx(loader,url){
  const response=await fetch(url)
  if(!response.ok)throw new Error('model load failed: '+url)
  const packed=await response.json()
  if(packed?.format==='mend-piece-base64-v1')return parsePackedPiece(bytesFromBase64(packed.data),url)
  if(packed.format!=='fbx-base64-v1'||typeof packed.data!=='string')throw new Error('bad packed model: '+url)
  return loader.parse(bytesFromBase64(packed.data),'')
}
