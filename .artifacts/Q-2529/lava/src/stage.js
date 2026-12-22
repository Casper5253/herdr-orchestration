'use strict'
let W,H,X,Y,c,sky,stage,screen,layer,ink,scale,petData
const mix=(x,y,k)=>x+(y-x)*k,wave=t=>Math.sin(Math.PI*clamp(t)),ease=t=>1-(1-clamp(t))**3
function tile(w,h){let a=document.createElement('canvas');a.width=w;a.height=h;return a}
function block(x,y,w,h,col){c.fillStyle=col;c.fillRect(round(x),round(y),round(w),round(h))}
function oval(x,y,w,h,col){
 for(let dy=-h;dy<=h;dy++){
  const half=round(w*Math.sqrt(Math.max(0,1-(dy/h)**2)))
  block(x-half,y+dy,half*2+1,1,col)
 }
}
function star(x,y,r,col){
 block(x-r,y,r*2+1,1,col);block(x,y-r,1,2*r+1,col)
 if(r>2)block(x-1,y-1,3,3,col)
}
function backdrop(){
 sky=tile(W,H);c=sky.getContext('2d')
 let seed=54787
 const rand=()=>((seed=seed*16807%2147483647)/2147483647)
 const colors=['#10142d','#151c39','#1c2546','#233158','#2d4166','#365572','#497080','#538888']
 const horizon=round(H*.74)
 for(let y=0;y<H;y++){
   const k=y/horizon*7
   block(0,y,W,1,colors[Math.min(7,Math.floor(k))])
   if(k%1>.78)for(let x=y%2;x<W;x+=2)block(x,y,1,1,colors[Math.min(7,Math.ceil(k))])
 }
 for(let i=0;i<W*.55;i++){
  const x=rand()*W,y=rand()*H*.61
  star(x,y,rand()>.918?1:0,rand()>.78?'#ffe9b5':'#829cc2')
 }
 for(let j=0;j<2;j++){
  const color=['#254461','#162f4b'][j]
  for(let x=0;x<W;x++){
   const crest=horizon-10-j*2-Math.abs(x-X)*.13+Math.sin(x*.068+j*2)*6+Math.sin(x*.15+j)*2+rand()*1.8+j*9
   block(x,crest,1,H,color)
  }
 }
 for(const s of [-1,1]){
  for(let i=0;i<W*.22;i+=4){
   const h=round((.24+rand()*.28)*(1-i/(W*.27))*H)
   const x=s>0?W-i:i
   for(let j=0;j<h;j+=2){
    let w=round(j*.19*(.65+.35*((j%13)/13)))
    block(x-w,Y-j*.2-h+j,2*w+1,3,'#101f39')
   }
  }
 }
 block(0,Y-9,W,H,'#16263a')
 for(let i=0;i<200;i++)block(rand()*W,Y-7+rand()*(H-Y+7),1+rand()*4,1,rand()>.55?'#2d4860':'#0e2038')
 const radius=Math.min(84,round(W*.39))
 oval(X,Y+9,radius+4,10,'#0a1427')
 oval(X,Y+5,radius,10,'#6c5343');oval(X,Y+3,radius,10,'#c38c4a')
 oval(X,Y+2,radius,10,'#36374c');oval(X,Y,radius,10,'#ad8e61')
 oval(X,Y,radius-2,9,'#56546a');oval(X,Y,radius-6,7,'#ad8e61')
 oval(X,Y,radius-8,6,'#454660')
 for(let i=0;i<5;i++)star(X+(i-2)*15,Y+10,i===2?2:1,'#ffda88')
 for(let i=0;i<W*.45;i++){
  const x=rand()*W
  if(Math.abs(x-X)<radius+1)continue
  block(x,Y-8-rand()*5,2,7,'#2b615e')
  if(i%4===0)star(x,Y-11-rand()*3,1,'#ecb566')
 }
 for(let i=0;i<12;i++){
  let x=rand()*W,y=rand()*H*.65
  if(Math.abs(x-X)>50)star(x,y,2,'#ffdb98')
 }
}

function sizeScene(canvas,w,h,k){
 W=w;H=h;X=round(W/2);Y=H-24;scale=k
 backdrop()
 canvas.width=W*k;canvas.height=H*k
 screen=canvas.getContext('2d',{alpha:false})
 screen.imageSmoothingEnabled=false
 stage=tile(W,H);c=stage.getContext('2d',{alpha:false});c.imageSmoothingEnabled=false
 layer=tile(W,H);ink=layer.getContext('2d')
 petData=ink.createImageData(W,H)
}
function heart(x,y,col){
 const rows=['0110110','1111111','1111111','0111110','0011100','0001000']
 rows.forEach((s,j)=>[...s].forEach((v,i)=>{if(v==='1')block(x+i-3,y+j-3,1,1,col)}))
}
function effect([at,kind,x,y,dur,n],r,t,p){
 if(t<at)return
 t=(t-at)/dur
 if(t>=1)return
 x+=X;y+=Y
 const col=r.tint,a=wave(t),q=ease(t),tau=2*Math.PI
 if(kind==='pool'){
  const rad=round(n*Math.min(ease(t*3),ease((1-t)*2.5)))
  if(rad<2)return
  oval(x,y+1,rad,6,'#511e1c')
  oval(x,y,rad-2,5,'#c4380d')
  oval(x,y,rad*.92,4,'#ff7608')
  for(let i=-rad*.86;i<rad*.83;i+=5){
   const h=Math.sin(i*.22+t*8)
   block(x+i,y-1+h*1.7,5,2,h>.1?'#ffe75b':'#ffb22b')
   if(i%3<1)block(x+i,y+3,4,1,'#812820')
  }
  return
 }
 if(kind==='drip'){
  const down=clamp((t-.18)/.43),fall=down**2,hit=clamp((t-.61)/.39)
  const rad=round(n*Math.min(1,ease(t*4))*(1-hit))
  if(rad<1)return
  const cy=round(y+(Y-y-rad)*fall+hit*rad),ry=Math.max(1,round(rad*(1.12+.32*down-hit)))
  const w=round(rad*(.91+2*hit))
  for(let j=1;j<=ry*2;j++)block(x-round(w*.52*(1-j/(ry*2))),cy-j,Math.max(1,round(w*(1-j/(ry*2)))),1,'#e44309')
  oval(x,cy,w,ry,'#9b2516')
  oval(x,cy-1,w*.84,Math.max(1,round(ry*.83)),'#ff7000')
  oval(x-1,cy-1,w*.57,Math.max(1,round(ry*.57)),'#ffe049')
  if(hit>0)for(let i=-2;i<=2;i++)block(x+i*hit*11,Y-wave(hit)*(9+4*Math.abs(i)),3,3,'#ffb62a')
  return
 }
 if(kind==='crust'){
  const grow=ease(t*6),part=clamp((t-.32)*2),cool=1-ease((t-.72)*3.58)
  const h=round((.68*n)*grow*cool)
  if(h<1)return
  for(let j=0;j<h;j++){
   const k=j/h,side=round(n*(1-.64*k**2)*grow*cool)
   const cut=round(Math.sin(j*.24)*5+Math.cos(j*.57)*2)
   for(let sign of [-1,1]){
    let start=x+cut+round(sign*part*part*45),width=side-sign*cut
    if(width<1)continue
    for(let i=0;i<width;i++){
     let edge=width-i, seam=i<2+part*5||Math.abs(i-14-2*Math.sin(j/4)-j*.65)<1.5||Math.abs(i-31+j*.61)<1.3
     let stone=edge<=2||j>=h-2?'#725050':((i+2*j+sign*7)%41<11?'#4c3434':'#2e2429')
     let hot=i<=1||j%9<2?'#fff086':i<3?'#ffab12':'#ec4910'
     block(start+i*sign,y-j,1,1,seam&&j/h<(t-.08)*4?hot:stone)
    }
   }
  }
  return
 }
 if(kind==='vent'){
  for(let i=0;i<130;i++){
   const u=i/129,R=n*(1-u*.86)*a,theta=t*5-u*10
   block(x+Math.cos(theta)*R,y+Math.sin(theta)*R,4,4,u<.33?'#ba2711':u<.72?'#ff7711':'#ffdc57')
  }
  return
 }
}
function fire(p,e,colour){
 const [at,type,ox,oy,dur,amount]=e,elapsed=p.t-at
 if(elapsed<0||elapsed>dur)return
 const tail=type==='tailfire',time=elapsed/dur
 const intensity=tail?ease(time*8):clamp(time*2.7)**1.5*(1-ease((time-.57)/.43))
 const phase=Math.floor(elapsed/55)
 const x=X+ox+(tail?p.x:0),y=Y+oy+(tail?p.y:0)
 const curve=(x)=>Math.sin(x)*.63+Math.sin(x*.71)*.37
 if(!tail&&intensity>.02){
   oval(x,y+1,round(56*intensity)+7,5,'#b63d2066')
   oval(x,y,round(43*intensity)+4,3,'#ffb637')
 }
 // Individual tongues curl through a red edge, hot orange and a pale core.
 const count=tail?3:9
 for(let j=0;j<count;j++){
  const u=j-(count-1)/2,offset=u*(tail?5:10)
  const h=round(amount*intensity*(.82+.18*curve(phase*.55+j*6.8))*(1-.45*Math.abs(2*u/count)))
  if(h<1)continue
  const w=Math.min(tail?7:15,h*.37)
  let lastX=round(x+offset)
  for(let i=0;i<h;i++){
   const k=i/h,wobble=curve(k*7-phase*.5+j*3)*k
   const middle=lastX=Math.min(lastX+1,Math.max(lastX-1,round(x+offset+wobble*w*.71+k*k*w*.28)))
   const span=Math.max(0,round(w*(1-k)**.82*(.88+.12*Math.sin(k*11+phase*.6+j))))
   for(const [a,b,col] of [[1,1,'#ef4315'],[.76,.86,colour],[.56,.64,'#ffcc2b'],[.27,.35,'#fff59c']]){
    if(k>=b)continue
    const l=round(span*a*(1-(k/b)**3))
    block(middle-l,y-i,2*l+1,1,col)
   }
  }
 }
}
let checks=0
function draw(r,art,ms){
 const p=sample(r,ms)
 c.drawImage(sky,0,0)
 if(p.open>0)oval(X+p.x,Y,round((31-Math.min(15,Math.abs(p.y)*.45))*Math.min(1,p.open/75)),3,'#222038')
 for(const e of r.fx){if(e[1]==='fire'||e[1]==='tailfire')fire(p,e,r.tint);else effect(e,r,p.t,p)}
 const pixels=renderPet(r,art,p,new Uint32Array(petData.data.buffer),W,H,X,Y)
 checks++
 ink.putImageData(petData,0,0)
 c.drawImage(layer,0,0)
 screen.drawImage(stage,0,0,W*scale,H*scale)
 return pixels
}
