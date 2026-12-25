import {audioContext as ac,soften} from './click.js'
let last=-1
export function sound(stage){
  if(!ac||ac.currentTime-last<.095)return
  const t=last=ac.currentTime
  const dur=[.15,.12,.28][stage]
  const b=ac.createBuffer(1,Math.floor(ac.sampleRate*dur),ac.sampleRate)
  const samples=b.getChannelData(0)
  for(let i=0;i<samples.length;i++)samples[i]=Math.random()*2-1
  const src=ac.createBufferSource(),filter=ac.createBiquadFilter(),gain=ac.createGain()
  src.buffer=b
  filter.type='bandpass'
  filter.frequency.value=[680,2400,5800][stage]
  filter.Q.value=[2.4,.55,1.6][stage]
  gain.gain.setValueAtTime(.0001,t)
  gain.gain.linearRampToValueAtTime([.44,.145,.245][stage],t+.018)
  gain.gain.exponentialRampToValueAtTime(.0001,t+dur)
  src.connect(filter).connect(gain)
  soften(gain,stage===2?3650:3900)
  src.start(t)
}
export function chime(){
  if(!ac)return
  for(const [i,hz] of [523.25,784,1174.66].entries()){
    const t=ac.currentTime+.23*i
    const src=ac.createOscillator(),g=ac.createGain()
    src.frequency.value=hz
    g.gain.setValueAtTime(.0001,t)
    g.gain.linearRampToValueAtTime(.015,t+.04)
    g.gain.exponentialRampToValueAtTime(.0001,t+2.1)
    src.connect(g).connect(ac.destination)
    src.start(t)
    src.stop(t+2.2)
  }
}
