// Adapted from the creator's sketches/kintsugi-3d sndClick, with a quieter attack.
const ac=window.AudioContext ? new AudioContext() : null
export function unlock(){
  if(ac?.state==='suspended')ac.resume()
}
// Two Butterworth sections roll off the top octave on the noise-based cues.
export function soften(input,hz){
  for(const q of [.541196,1.306563]){
    const filter=ac.createBiquadFilter()
    filter.type='lowpass'
    filter.frequency.value=hz
    filter.Q.value=20*Math.log10(q)
    input.connect(filter)
    input=filter
  }
  input.connect(ac.destination)
}
export function click(){
  if(!ac)return
  const at=ac.currentTime
  const vary=()=>2**((Math.random()*4-2)/12)
  const tone=ac.createOscillator(),g=ac.createGain()
  tone.type='triangle'
  tone.frequency.value=1500*vary()
  g.gain.setValueAtTime(.0001,at)
  g.gain.linearRampToValueAtTime(.05,at+.005)
  g.gain.exponentialRampToValueAtTime(.0001,at+.095)
  const mix=ac.createGain()
  soften(mix,4700)
  tone.connect(g).connect(mix)
  tone.start(at)
  tone.stop(at+.11)
  const buf=ac.createBuffer(1,Math.floor(ac.sampleRate*.06),ac.sampleRate)
  const ch=buf.getChannelData(0)
  for(let i=0;i<ch.length;i++)ch[i]=(Math.random()*2-1)*(1-i/ch.length)*.12
  const burst=ac.createBufferSource(),filter=ac.createBiquadFilter()
  burst.buffer=buf
  filter.type='bandpass'
  filter.frequency.value=2300*vary()
  filter.Q.value=1.4
  burst.connect(filter).connect(mix)
  burst.start(at)
  return {state:ac.state,at,baseLatency:ac.baseLatency}
}
export {ac as audioContext}
