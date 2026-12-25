export default {
  route:'plum', label:'Plum dish', order:10,
  async build(surface){
    const {plumDish}=await import('../plum-dish.js')
    return plumDish(surface)
  }
}
