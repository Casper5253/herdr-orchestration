import {build,preview} from 'vite'
import {resolve} from 'node:path'
import {existsSync,mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {execFileSync} from 'node:child_process'
import {get} from 'node:http'
import assert from 'node:assert/strict'

process.chdir(import.meta.dirname)
const root=resolve('../../.artifacts/Q-2251')
const current=resolve(root,'current.txt')
const check=process.argv.includes('--check')
const config={configFile:false,envFile:false,preview:{host:'127.0.0.1',port:5186,strictPort:true}}
if(check||!existsSync(current)){
  if(check)for(const test of ['test-gold-grade.mjs','test-round9.mjs']){
    execFileSync(process.execPath,[test],{stdio:'inherit'})
  }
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
    await new Promise((ok,fail)=>get(url,r=>{
      let html=''
      r.on('data',chunk=>html+=chunk)
      r.on('end',()=>r.statusCode===200&&html.includes('data-mend')&&html.includes('/assets/')?ok():fail(Error('missing mend build')))
    }).on('error',fail))
    assert(existsSync(resolve(outDir,'Bowl_Shards.fbx')))
    assert(existsSync(resolve(outDir,'joins.json')))
    console.log('Served production mend page with bowl and joins')
  }finally{await server.close()}
}
