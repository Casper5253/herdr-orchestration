import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {existsSync,mkdirSync,readFileSync,readdirSync,writeFileSync} from 'node:fs'
import {resolve} from 'node:path'

process.chdir(import.meta.dirname)
const check=process.argv.includes('--check')
const root=resolve('dist-round10')
const current=resolve(root,'current.txt')
if(check){
  const run=(...args)=>execFileSync(process.execPath,args,{stdio:'inherit'})
  run('--check','capture-round10.mjs')
  run('test-gold-grade.mjs')
  run('test-round9.mjs')
  run('test-dish.mjs')
  for(const hz of [30,60,144]){
    for(const piece of ['bowl','plum'])run('test-round10.mjs',piece,String(hz))
  }
}

const {build,preview}=await import('vite')
const config={configFile:false,envFile:false,preview:{host:'127.0.0.1',port:5186,strictPort:true}}
if(check||!existsSync(current)){
  mkdirSync(root,{recursive:true})
  const outDir=resolve(root,'build-'+Date.now())
  await build({...config,build:{outDir,emptyOutDir:false,rollupOptions:{input:'mend.html'}}})
  writeFileSync(current,outDir)
}
const outDir=readFileSync(current,'utf8')
const server=await preview({...config,build:{outDir}})
const url='http://127.0.0.1:5186/mend.html'
console.log(url)
if(check){
  try{
    async function read(path){
      const response=await fetch(new URL(path,url))
      assert.equal(response.status,200,path)
      return response.text()
    }
    const html=await read(url)
    assert(html.includes('data-mend')&&html.includes('/assets/'))
    assert.match(html,/id="next-piece" href="\?piece=plum" hidden/)
    assert.equal(await read('?piece=plum'),html)
    const assets=readdirSync(resolve(outDir,'assets')).filter(name=>name.endsWith('.js'))
    const scripts=[]
    for(const name of assets)scripts.push(await read('/assets/'+name))
    assert(scripts.some(s=>s.includes('plumDish')))
    assert(scripts.some(s=>s.includes('Target_')))
    for(const name of ['Bowl_Shards.fbx','Workbench.fbx','joins.json','porcelain.jpg','stoneware.jpg']){
      assert(existsSync(resolve(outDir,name)),name)
    }
    console.log('Both routes, reveal choice, production modules and workshop assets passed')
  }finally{await server.close()}
}
