import test from 'node:test';
import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {createPinia,setActivePinia} from 'pinia';

async function load(api){
  globalThis.apiDouble=api;
  await mkdir('.test-build',{recursive:true});
  const outfile=resolve('.test-build/store-'+Date.now()+'.mjs');
  await build({entryPoints:['src/stores/workbench.ts'],outfile,bundle:true,platform:'node',format:'esm',packages:'external',plugins:[{name:'http-boundary',setup(b){b.onResolve({filter:/^\.\.\/api$/},()=>({path:'api',namespace:'stub'}));b.onLoad({filter:/.*/,namespace:'stub'},()=>({contents:'export const api=globalThis.apiDouble;'}));}}]});
  setActivePinia(createPinia());
  return (await import(pathToFileURL(outfile).href)).useWorkbench();
}
function report(id){return {analysisId:id,state:'SUCCEEDED',error:null,taskId:null,providerMode:'real-model',aiVerified:true,sourceMode:'fixture',usageSummary:{currency:'CNY',knownCost:'0.01',realProviderSends:2},trace:{steps:[]},result:{skuId:id==='A'?'SKU-A':'SKU-B'}};}
test('late selection cannot replace current SKU report or action analysis',async()=>{
  let release;
  const pending=new Promise(r=>release=r);
  const api={createAnalysis:async sku=>sku==='SKU-A'?pending:{id:'B'},getAnalysis:async id=>({id,status:'SUCCEEDED',stage:null,tasks:[]}),getReport:async id=>report(id)};
  const store=await load(api);
  const first=store.select('SKU-A');await store.select('SKU-B');
  release({id:'A'});await first;
  assert.equal(store.selected,'SKU-B');assert.equal(store.analysisId,'B');assert.equal(store.report.result.skuId,'SKU-B');
});
test('late followup cannot replace a newly selected SKU',async()=>{
  let release;
  const pending=new Promise(r=>release=r);
  const api={createAnalysis:async sku=>({id:sku==='SKU-A'?'A':'B'}),getAnalysis:async id=>({id,status:'SUCCEEDED',stage:null,tasks:[]}),getReport:async id=>report(id),followup:async()=>pending};
  const store=await load(api);await store.select('SKU-A');
  const followup=store.ask('why');await store.select('SKU-B');release({id:'A'});await followup;
  assert.equal(store.analysisId,'B');assert.equal(store.report.result.skuId,'SKU-B');
});
