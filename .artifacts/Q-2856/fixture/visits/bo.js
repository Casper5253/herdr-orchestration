import {SAMPLE_DAY_ID,SAMPLE_JOURNEY} from '../journey-day.js'
import {visitForDay} from '../visit-day.js'

export default visitForDay({
  hash:'bo',dayId:SAMPLE_DAY_ID,data:SAMPLE_JOURNEY,
  wrapping:'ferry',payment:{kind:'shop',base:7}
})
