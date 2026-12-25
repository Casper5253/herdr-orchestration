export const storySteps=[
  {step:1,onBench:'empty bench; a small knitted scarf tied as a bundle slides in and rocks',line:"It's the cat's dish. Can it be whole before Mum gets home?",small:'Noor, seven years old',ends:'tap the bundle'},
  {step:2,onBench:'knot opens, scarf falls flat, nine shards move to their places; scarf folds at the edge',line:'',ends:'all nine shards are loose on the mat'},
  {step:3,onBench:'the existing four mending phases',line:'',ends:'last gold complete'},
  {step:4,onBench:'finished dish turns once, then leaves with the scarf',line:"The cat won't even notice. I will.",ends:'dish and scarf leave the near edge'},
  {step:5,onBench:'four buttons roll in one at a time and fall still',line:"It's all the money I have. The red one is the best one.",ends:'buttons lie still'},
  {step:6,onBench:'buttons drop into the glass jar; the jar remains after reload',line:'',ends:'Mend another piece opens the pieces'}
]

export default {
  hash:'noor',
  visitor:{id:'noor',name:'Noor',knock:'two-knocks',exit:storySteps[3].line},
  wrapping:'scarf',
  line:storySteps[0].line,
  small:storySteps[0].small,
  piece:'honey-dip',
  payment:{kind:'buttons',line:storySteps[4].line,colors:[0xa82622,0x245f9f,0xd8c7a3,0xd8c7a3]}
}
