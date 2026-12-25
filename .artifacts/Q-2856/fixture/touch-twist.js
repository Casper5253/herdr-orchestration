export function twistDelta(from,to){
 return TAUWRAP(to-from)
}
const TAU=Math.PI*2
const TAUWRAP=v=>((v+Math.PI)%TAU+TAU)%TAU-Math.PI
// Where the held thing sits, seen from the finger: straight above it, or beside it when the phone
// lies on its side and there is no height to spare.
export function clearOfFinger(lift){
 return innerHeight<500?{x:-lift*.87,y:-lift*.28}:{x:0,y:-lift}
}
export class TwistTracker{
 constructor(){this.primaryId=null;this.secondaryId=null;this.lastAngle=0}
 active(){return this.primaryId!=null&&this.secondaryId!=null}
 handles(id){return this.active()&&(id===this.primaryId||id===this.secondaryId)}
 begin(primaryId,secondaryId,primary,secondary){
  if(this.active())return false
  this.primaryId=primaryId
  this.secondaryId=secondaryId
  this.lastAngle=Math.atan2(secondary.y-primary.y,secondary.x-primary.x)
  return true
 }
 rotate(id,primary,secondary){
  if(!this.handles(id))return 0
  const angle=Math.atan2(secondary.y-primary.y,secondary.x-primary.x)
  const delta=twistDelta(this.lastAngle,angle)
  this.lastAngle=angle
  return delta*180/Math.PI
 }
 end(id){
  if(!this.active()||(id!==this.primaryId&&id!==this.secondaryId))return false
  this.primaryId=this.secondaryId=null
  return true
 }
}
