import {PIECES,findPiece} from './pieces.js'
import {VISITS,visitFromHash} from './visits.js'

export const MEND_PIECES=Object.freeze([...PIECES,...VISITS])

export function pieceFromHash(hash=''){
  let key=String(hash??'').replace(/^#/,'')
  try{key=decodeURIComponent(key)}catch{key=''}
  return visitFromHash(hash)??findPiece(key)??MEND_PIECES[0]
}

export function hashForPiece(route){
  return '#'+(findPiece(route)??MEND_PIECES[0]).hash
}

export function hashFromPieceHref(href){
  const text=String(href??'')
  if(text.startsWith('#'))return '#'+pieceFromHash(text).hash
  const query=text.split('?')[1]??''
  const route=new URLSearchParams(query.split('#')[0]).get('piece')
  return hashForPiece(route)
}

function choosePiece(hash){
  if(location.hash===hash)location.reload()
  else location.hash=hash
}

function boot(){
  const selected=pieceFromHash(location.hash)
  globalThis.__KINTSUGI_MEND_PAGE__={strict:true,piece:selected.route,hash:selected.hash}
  // Folded while mending: one stray tap on another piece would lose the work.
  const picker=document.createElement('details')
  picker.id='piece-picker'
  picker.style.cssText='position:fixed;right:3vw;top:calc(3vh + 48px);z-index:4;color:#ffefd2;font:16px Georgia,serif;text-align:right'
  const face='background:#271611df;border:1px solid #ffe3ac47;border-radius:8px'
  const toggle=document.createElement('summary')
  toggle.textContent='Pieces'
  toggle.style.cssText=face+';display:inline-flex;align-items:center;min-height:44px;padding:0 12px;cursor:pointer;list-style:none'
  const nav=document.createElement('nav')
  nav.setAttribute('aria-label','Choose piece')
  nav.style.cssText=face+';display:grid;max-height:calc(94vh - 112px);overflow-y:auto;gap:4px;margin-top:6px;padding:4px'
  picker.append(toggle,nav)
  document.addEventListener('pointerdown',event=>{if(!picker.contains(event.target))picker.open=false},true)
  for(const piece of MEND_PIECES){
    const link=document.createElement('a')
    link.href='#'+piece.hash
    link.textContent=piece.label
    link.dataset.piece=piece.hash
    link.style.cssText='display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:0 10px;border-radius:999px;color:#ffefd2;text-decoration:none;white-space:nowrap'
    if(piece===selected){
      link.setAttribute('aria-current','true')
      link.style.background='#eda44a38'
      link.style.color='#ffd88a'
    }
    nav.append(link)
  }
  document.body.prepend(picker)
  document.addEventListener('click',event=>{
    const replay=event.target.closest?.('#next-piece')
    if(replay){
      event.preventDefault()
      choosePiece(hashFromPieceHref(replay.getAttribute('href')))
    }
  },true)
  window.addEventListener('hashchange',()=>location.reload())
  import('./main.js')
}

if(typeof document!=='undefined'&&document.body?.hasAttribute?.('data-mend-page'))boot()
