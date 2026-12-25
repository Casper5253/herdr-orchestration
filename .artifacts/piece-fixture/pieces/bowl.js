export default {
  route:'bowl', label:'Bowl', order:40, startGold:true,
  asset:mending=>mending?'Bowl_Shards.fbx':'Bowl_Whole.fbx',
  build(surface,bowl){
    bowl.position.y=-.0376
    return {bowl}
  }
}
