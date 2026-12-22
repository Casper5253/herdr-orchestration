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
 if(kind==='shadow'){oval(x+p.x+36,Y-1,round(46*a),round(6*a),'#211234');return}if(kind==='crumb'){
  for(let i=0;i<n;i++){
   const k=clamp(t*(1.4-i*.05)),h=Y-y
   block(x+(i%2?1:-1)*(8+i*3)*k,y+h*k*k-13*wave(k),i%3+2,2,i%2?'#ee942d':'#ffe19a')
  }
  return
 }
 if(kind==='prism'){
  const cols=['#ff5949','#ff9d27','#ffe94a','#8ae442','#46e5dc','#819bff','#db88fb']
  for(let i=0;i<7;i++){
   let rad=6+i*3+80*q
   for(let j=0;j<120;j++){
    const u=j*Math.PI/119
    if(u<Math.PI*(1-a)*.49||u>Math.PI*(1+a)*.51)continue
    block(x+rad*Math.cos(u),y-rad*Math.sin(u),2,2,cols[i])
   }
  }
  return
 }
 if(kind==='bubble'){
  const rad=round(4+n*a)
  for(let m=0;m<rad*7;m++)block(x+rad*Math.cos(m/rad),y+rad*Math.sin(m/rad)-8*q,1,1,col)
  star(x-rad*.56,y-rad*.58-8*q,1,'#ffffff')
  return
 }
 if(kind==='heart'){heart(x,y-14*q,col);return}
 if(kind==='glint'){star(x,y,round(a*n),col);return}
 if(kind==='leap'||kind==='hop'||kind==='ember'||kind==='fall'){
  const pos=u=>kind==='leap'?[x+90*u,y-68*u-62*wave(u)]:kind==='hop'?[x+53*u,y-59*u-28*wave(u)]:kind==='ember'?[x+21*wave(u*1.1),y-6*wave(u*3)]:[x+38*(1-u),y-92*(1-u*u)]
  for(let i=0;i<5;i++){const [x0,y0]=pos(clamp(t-i*.05));star(x0,y0,i?i===1?1:0:2,i?col:'#fff7db')}
  return
 }
 for(let i=0;i<n;i++){
   const j=i%2?-1:1,theta=tau*i/n,d=(i*17%11),color=i%3?col:'#fff1bc',b=round(a*(1+i%3)*.65)
   const sn=Math.sin(theta),cs=Math.cos(theta)
   switch(kind){
   case 'rainbow':{
    const palette=['#ff8b89','#ffc77c','#fff0ad','#86efcc','#91cbff','#b299ee']
    for(let i=0;i<6;i++)for(let k=0;k<200*ease(t*2.7);k++){
     if(k<200*ease((t-.58)*2.4))continue
     const angle=k*Math.PI/200,R=n-2*i
     block(x+Math.cos(angle)*R,y-Math.sin(angle)*R,2,2,palette[i])
    }
    return
   }
   case 'coin':{
    const u=x+q*61,v=y-6*wave(t)
    oval(u,v,4,4,'#a94216');oval(u,v,3,3,col)
    block(u+round(Math.cos(t*14)*2),v-2,1,5,'#fffada')
    return
   }
   case 'rain':{
    const v=(t*2.35+i*.157)%1
    const base=x+(i*47%131)-65
    let final=base+6
    const span=Math.abs(final-x)
    const stop=span<46?y-91+round(span*span*.017):y
    block(base+v*6,stop-(1-v)*100,1,6,color)
    if(v>.89&&span<46)block(final+3,stop-3,2,1,col)
    break
   }
   case 'dream':{
    const v=clamp(t*1.6-i*.31)
    if(v<=0||v>=1)break
    const u=x-v*16+3*Math.sin(v*8),z=y-45*v
    const r=round(2+4*wave(v))
    block(u,z,r,1,col);block(u,z+r-1,r,1,col)
    for(let k=1;k<r-1;k++)block(u+r-1-k,z+k,1,1,col)
    break
   }
   case 'fog':{
    const u=x+cs*(51+19*q)+j*28*(1-q),v=y-sn*9-(1-q)*i*3
    oval(u,v,round(16*a),round(2*a)+1,i%3?'#d8effd99':'#96abe499')
    break
   }
   case 'meteor':{
    const f=clamp(t*1.14-i*.012)
    const u=x+61*(1-f**1.5),v=y-59*(1-f**1.5)
    star(u,v,round(4*(1-i/n)),color)
    break
   }
   case 'leaf':{
    const m=clamp(t*2.7),caught=ease(m),u=x+Math.sin(6.283*m)*13+p.x,v=y+caught*67+p.y
    for(let z=0;z<7;z++)block(u+z,v+z,round(Math.sin(z*.45)*5)+1,2,col)
    block(u-1,v-1,2,2,'#674021');break
   }
   case 'moon':{
    const R=round(n*Math.min(ease(t*4),ease((1-t)*5)))
    if(R<1)return
    for(let k=-R;k<=R;k++){
      const side=round(Math.sqrt(R*R-k*k))
      const inner=round(Math.sqrt(Math.max(0,R*R-(k+R*.4)**2)))
      const right=k+R*.4>R?side:Math.min(side,round(.48*R)-inner)
      if(right>=-side)block(x-side,y+k,1+side+right,1,col)
    }
    return
   }
   case 'howl':{
    for(let i=0;i<3;i++){
     const v=clamp(t*1.6-i*.27)
     if(!v||v>=1)continue
     for(let k=0;k<24;k++){
       const angle=3.12+k*.044,rad=4+q*7+27*v
       block(x+Math.cos(angle)*rad,y+Math.sin(angle)*rad,1,1,col)
     }
    }
    return
   }
   case 'thread':{
    const path=[[0,0],[24,0],[24,-27],[7,-27],[7,-48],[54,-48],[54,-16],[77,-16],[77,-57],[98,-57]]
    const step=t*9
    for(let s=0;s<9;s++){
     const [a0,b0]=path[s],[a1,b1]=path[s+1]
     for(let u=0;u<=1;u+=.02){
      if(s+u>step||s+u<step-3)continue
      block(x+mix(a0,a1,u),y+mix(b0,b1,u),2,2,s+u>step-.1?'#fff791':col)
     }
    }
    return
   }
   case 'spring':{
    const v=t*(1.55+i%3*.07)-i*.04
    if(v>=0&&v<1)star(x+j*(5+d*2)*v,y-(32+d*5)*wave(v),b,color)
    break
   }
   case 'echo':{
    const j0=i%2?1:-1
    const l=round(4+Math.abs(Math.sin(t*7+i*14))*21*a)
    block(x+j0*(39+Math.floor(i/2)*4),y-l/2,2,l,color);break
   }
   case 'bubbles':{
    const phase=clamp(t*1.35-(i%4)*.11),rad=round((2+i%4)*wave(phase))
    if(rad>0){
     const u=x+cs*53+wave(phase)*j*4,v=y-phase*(54+5*d)
     for(let m=0;m<rad*7;m++)block(u+rad*Math.cos(m/rad),v+rad*Math.sin(m/rad),1,1,color)
     block(u-1,v-rad+1,1,1,'#fff')
    }
    break
   }
   case 'leaves':{
    const u=x+sn*(29+d*2)+11*Math.cos(5*t+i),v=y+(80+d*3)*t-d
    block(u,v,4,2,color);block(u+j*2,v-1,2,2,col);break
   }
   case 'dust':block(x+j*(12+q*(14+d*3)),y-2-(4+d)*a,round(4*(1-t)),2,color);break
   case 'wave':star(x+cs*q*67,y+sn*q*8,b,color);break
   case 'speed':block(x-15-q*33,y-i*6,round(a*(10+d)),1,color);break
   case 'rays':for(let l=0;l<14*a;l++)block(x+cs*(26+q*33+l),y+sn*(26+q*33+l),1,1,color);break
   case 'orbit':{
    const v=theta+t*t*6
    star(x+Math.cos(v)*(82+d)*(1-t),y+Math.sin(v)*(28+d)*(1-t),b,color);break
   }
   case 'trail':star(x-i*9,y-23*wave(i/n)-15*t+(i%3)*3,round(wave(t-i*.065)),color);break
   case 'snow':star(x+cs*(54+d)+6*Math.sin(6*t+i),y+q*(60+d)-d*5,b,color);break
   case 'ring':star(x+cs*q*(42+d),y+sn*q*(17+d)-12*q,b,color);break
   case 'lightning':block(x+j*(5+d*3),y-4*i,round(2*a),round((6+d)*a),color);break
   default:{
     const rad=(kind==='puff'?24:49)*(d*.038+.74)*q
     star(x+cs*rad,y+sn*rad+(kind==='puff'?-12:8)*t*t,b,color)
   }
   }
 }
}
function fire(p,e,colour){
 const [at,type,ox,oy,dur,amount]=e,elapsed=p.t-at
 if(elapsed<0||elapsed>dur)return
 const shade=type==='shade', tail=type==='tailfire',time=elapsed/dur
 const intensity=tail?ease(time*8):clamp(time*2.7)**1.5*(1-ease((time-.57)/.43))
 const phase=Math.floor(elapsed/55)
 const x=X+ox+(tail?p.x:0),y=Y+oy+(tail?p.y:0)
 const curve=(x)=>Math.sin(x)*.63+Math.sin(x*.71)*.37
 if(!tail&&!shade&&intensity>.02){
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
   for(const [a,b,col] of shade?[[1,1,'#2d1948'],[.76,.86,'#6933ac'],[.56,.64,colour],[.27,.35,'#debaff']]:[[1,1,'#ef4315'],[.76,.86,colour],[.56,.64,'#ffcc2b'],[.27,.35,'#fff59c']]){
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
 for(const e of r.fx){if(e[1]==='shade')fire(p,e,r.tint);else if(e[1]==='fire'||e[1]==='tailfire')fire(p,e,r.tint);else effect(e,r,p.t,p)}
 const pixels=renderPet(r,art,p,new Uint32Array(petData.data.buffer),W,H,X,Y)
 checks++
 ink.putImageData(petData,0,0)
 c.drawImage(layer,0,0)
 screen.drawImage(stage,0,0,W*scale,H*scale)
 return pixels
}
