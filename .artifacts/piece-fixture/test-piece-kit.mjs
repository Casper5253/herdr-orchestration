import assert from 'node:assert/strict'
import {PIECES,findPiece,buildPiece,paintMap} from './pieces.js'
import {pieceFromHash,hashFromPieceHref} from './mend-page.js'
import {PLAYABLE_PIECES} from './shelf.js'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {FBXLoader} from 'three/addons/loaders/FBXLoader.js'
import {Group} from 'three'
import {metal} from './metal.js'

function load(name){
  const b=readFileSync('public/'+name)
  return new FBXLoader().parse(b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength),'')
}
// PIECE_ROW=<route> checks one piece without the big game assets, for a seat that has only the code.
const only=process.env.PIECE_ROW
const asset=name=>only?Buffer.alloc(0):readFileSync('public/'+name)
const joins=only?null:JSON.parse(readFileSync('public/joins.json','utf8'))
globalThis.fetch=async url=>{
  if(url!=='/joins.json')throw Error(url)
  return {json:()=>joins}
}
function digest(...parts){
  const hash=createHash('sha256')
  for(const part of parts)hash.update(ArrayBuffer.isView(part)?part:JSON.stringify(part))
  return hash.digest('hex')
}
async function capture({bowl,seams,fit},pixels,projection){
  const mesh=[]
  bowl.updateMatrixWorld(true)
  bowl.traverse(m=>{
    if(!m.isMesh)return
    const g=m.geometry
    mesh.push(m.name,m.matrixWorld.elements,g.groups,g.index?.array??null)
    for(const key of Object.keys(g.attributes).sort())mesh.push(key,g.attributes[key].array)
  })
  const zones=await metal(new Group(),seams)
  const scores=zones.map(z=>({
    cells:z.cells.length,lines:z.paintLines.map(l=>[l.main.length,l.branches.length,l.length]),
    targets:[0,.5,1].map(t=>z.fit(Array(fit?.slots.length??7).fill(t)))
  }))
  for(const zone of scores)assert.ok(zone.targets.every(Number.isFinite),'invalid score target, check the seam pair numbers')
  return [digest(...mesh),digest(pixels,projection,asset('pits.jpg')),digest(fit??null,seams??joins,scores)]
}

// Captured from 382da14 before extracting the four definitions. In order,
// mesh buffers and transforms, glaze and bump bytes, fit and gold targets.
const golden={
  "bowl": [
    "f90625459be3c77e9db6da901f8d6cbce1d3b66cf1082ebf441a98ab7da5faeb",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "f447a3a1fc7cd42e7a52a28831c27b2284f0809f8adcf8958c305fef155f21aa"
  ],
  "vase": [
    "5bc76254550de5f76c01b37c252dec6bfe72abd531dbcb9c6286584563d34274",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "02cfff96632e29196cc2716fef9a39d5895e85f94a6bb082fd63d7a0ea08489d"
  ],
  "honey-dip": [
    "f3f1bac92f5affe9060f13353a4b01809f265328141e72e98545f28f82676d37",
    "c39327f2d81c05f32bb8f4ca90364565ce6b880d99815e2084ee3866ea363324",
    "674e4a82189392b1beb6e032fced702796331c32f429cae9d0650c1d74a12771"
  ],
  "plum": [
    "43e055e0a83ff25cbf01001a06e2c78a392a28e655110f8ef75d1860cb57aa5c",
    "d482f6c381ac7026fe31275e2d85ee2cd1b98d6333b825189c375d6ad8d950c9",
    "3aa56417a9ccaaeacc848a4e22d9472713e8ea8c71aff8bf998d71b6e280435d"
  ]
}

assert.deepEqual(PLAYABLE_PIECES.map(p=>p.route),PIECES.map(p=>p.route))
for(const piece of PIECES.filter(piece=>!only||piece.route===only)){
  const {route,hash,order,label,row,paint,hardware}=piece
  assert.ok(label&&Number.isFinite(order),route+' label and order')
  assert.ok(hardware===null||['knob','strap','spout','cap'].includes(hardware),route+' hardware')
  assert.equal(pieceFromHash('#'+hash),piece)
  assert.equal(findPiece(route),piece)
  assert.equal(hashFromPieceHref('?piece='+route),'#'+hash)
  const model=piece.asset?load(piece.asset(true)):undefined
  const built=await buildPiece(piece,{},model)
  if(row){
    assert.equal(built.fit.slots.length,row.strips+1)
    assert.equal(built.fit.angles.length,row.strips+1)
    assert.equal(built.seams.reveal.href,'?piece='+route)
  }
  const map=paint&&paintMap(piece)
  if(map){
    assert.equal(map.pixels.length,map.width*map.height*4)
    if(paint.inside!==paint.outside)assert.equal(typeof paint.projection,'function',route+' face projection')
    for(const mesh of built.bowl.children){
      const g=mesh.geometry,uv=g.attributes.uv
      if(paint.projection)for(let i=0;i<g.groups[0].count;i++){
        assert.ok(uv.getX(i)>=0&&uv.getX(i)<=(paint.wrap?2:1)&&uv.getY(i)>=0&&uv.getY(i)<=1,route+' glaze UV')
      }
      // A triangle from one edge of the image to the other smears the whole painting across the wall.
      if(paint.projection&&mesh!==built.bowl.children.at(-1))for(let i=0;i<g.groups[0].count;i+=3){
        const u=[0,1,2].map(k=>uv.getX(i+k))
        assert.ok(Math.max(...u)-Math.min(...u)<.4,route+' paint wraps inside a triangle')
      }
    }
  }
  const actual=await capture(built,map?.pixels??asset('porcelain.jpg'),paint?.bounds?.(row)??null)
  if(golden[route])assert.deepEqual(actual,golden[route],route+' mesh, glaze, fit and scores')
  console.log('PASS',route,golden[route]?'unchanged':'built',...actual.map(h=>h.slice(0,12)))
  if(route==='pear-saucer')checkPear(built,map)
}
assert.ok(!only||findPiece(only),'no piece '+only)
for(const route of Object.keys(golden))assert.ok(findPiece(route))
assert.ok(findPiece('pear-saucer'))

function checkPear({bowl,seams},map){
  assert.equal(bowl.children.length,7)
  const cut=seams.lines[1].slice(3).map(v=>v.p)
  const rim=cut[0].z
  const pixel=(x,z,inside)=>{
    const u=.5+x/.134,v=(.5+z/.134+Number(inside))/2
    const i=Math.floor((1-v)*map.height)*map.width+Math.floor(u*map.width)
    return Array.from(map.pixels.slice(i*4,i*4+3))
  }
  function onCut(mm,inside=true){
    const z=rim-mm/1000
    const j=cut.findIndex(p=>p.z<=z)
    const a=cut[j-1],b=cut[j]
    return pixel(a.x+(b.x-a.x)*(z-a.z)/(b.z-a.z),z,inside)
  }
  assert.ok(onCut(5)[0]<120,'olive leaf touches cut zero')
  for(let mm=6;mm<12;mm+=.25)assert.ok(onCut(mm)[2]>180,'only gold makes the stalk')
  assert.ok(onCut(13)[2]<120,'pear neck reaches the stalk')
  assert.ok(onCut(24)[2]<120&&onCut(24,false)[2]>180,'fruit only on the inside')
  assert.ok(pixel(0,0,true)[2]>180,'cup seat stays clear')
  const {attributes:{uv}}=bowl.children.at(-1).geometry
  assert.ok(uv.getY(0)<.5&&uv.getY(3)>.5,'centre uses both faces of the map')
  console.log('PASS pear has seven shards and a bare 7 mm stalk on cut zero')
}
