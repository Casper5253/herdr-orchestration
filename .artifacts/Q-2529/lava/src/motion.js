'use strict'
const clamp=x=>Math.max(0,Math.min(1,x)),round=Math.round
function sample(r,ms){
 let i=1
 while(i<r.path.length-1 && ms>=r.path[i][0])i++
 const a=r.path[i-1],b=r.path[i],u=clamp((ms-a[0])/(b[0]-a[0]))
 const k=b[6]==='in'?u*u:b[6]==='out'?1-(1-u)**3:b[6]==='line'?u:u*u*(3-2*u)
 const v=j=>round(a[j]+(b[j]-a[j])*k)
 return {x:v(1),y:v(2),open:v(3),dx:v(4),dy:v(5),t:ms>=r.contact&&ms<r.contact+r.stop?r.contact:ms,beat:i}
}
function leader(r,x,y){
 const m=r.part
 if(!m)return false
 if(m==='grin'){
   let a=((x-34)/15)**2,h=round(46-4*a)
   return x>=20&&x<=49&&y>=h&&y<h+round(11-6*a)
 }
 return m.some(([l,t,w,h])=>x>=l&&x<l+w&&y>=t&&y<t+h)
}
function rank(r,x,y){
 const [a,b]=r.anchor
 switch(r.mask){
  case 'stripes': return Math.abs(x-50)*1.48+((Math.floor(y/3)*7)%11)*2.5
  case 'light': return Math.min(99,Math.hypot(x-a,y-b)*.89)
  case 'right': return 99-x
  case 'left': return x
  case 'ground': return 99-y
  case 'sparkle': return (x*17+y*23+x*y*3)%100
  case 'split': return Math.abs(y-b)*99/Math.max(b,100-b)
  case 'curtain':return Math.abs(x-50)*1.98
  default: return y
 }
}
function prepare(r,data){
 let cells=[],base=0
 for(let i=0;i<10000;i++){
   const x=i%100,y=i/100|0
   if(!data[i])continue
   base=Math.max(base,y+1)
   cells.push([x,y,data[i],leader(r,x,y),rank(r,x,y)])
 }
 if(base!==r.base||cells.length!==r.count)throw Error('Source mismatch '+r.id)
 return {cells,raw:data}
}
// Only integer translation, declared mask and leading fragment. Never resample a sprite.
function renderPet(r,art,p,out,w,h,X,Y){
 out.fill(0)
 const left=X-50+p.x, top=Y-r.base+p.y
 for(const [x,y,col,lead,threshold] of art.cells){
   if(lead?p.open<0:p.open<=threshold)continue
   const u=left+x+(lead?p.dx:0),v=top+y+(lead?p.dy:0)
   if(u<0||u>=w||v<0||v>=h||r.clip&&v>=Y)continue
   out[v*w+u]=col
 }
 // Check the completed pet layer independently by inverse coordinate lookup.
 let count=0
 for(let i=0;i<out.length;i++){
   if(!out[i])continue
   const x=i%w-left,y=(i/w|0)-top
   const match=(u,v,part)=>u>=0&&u<100&&v>=0&&v<100&&
    art.raw[v*100+u]===out[i]&&leader(r,u,v)===part&&
    (part?p.open>=0:p.open>rank(r,u,v))
   if(!(match(x,y,false)||r.part&&match(x-p.dx,y-p.dy,true))||r.clip&&y+top>=Y)
     throw Error('Pixel mismatch '+r.id+' at '+p.t+' ms')
   count++
 }
 if(p.t>=r.duration&&count!==r.count)throw Error('Incomplete final pose '+r.id)
 return count
}
if(typeof module!=='undefined')module.exports={sample,prepare,renderPet}
