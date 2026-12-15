import {errorText} from './presentation'
import type { AnalysisView,Execution,Overview,Proposal,ReportEnvelope,SkuListResponse } from './types'
import type { InventoryContext } from './stores/workbench'
import type {InventoryConfig} from './inventoryTypes'
import type { ScanQuery,ScanResult } from './queueTypes'
const BASE='/api/v1/replenishment'
let identity=''
let csrf=''
let invalidated=false
const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('cx-session'):null
function clearIdentity(returnTo?:string){invalidated=true;window.dispatchEvent(new Event('hub-session-invalid'));location.replace('/login'+(returnTo?'?next='+encodeURIComponent(returnTo):''))}
channel?.addEventListener('message',()=>clearIdentity())
async function session(){
  const response=await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'})
  if(!response.ok){clearIdentity();throw new Error('SESSION_REQUIRED')}
  const body=await response.json()
  const current=JSON.stringify(body.identity)+body.csrfToken
  if(identity&&current!==identity){clearIdentity();throw new Error('SESSION_CHANGED')}
  identity=current;csrf=body.csrfToken
  return body
}
window.addEventListener('focus',()=>{session().catch(()=>{})})
setInterval(()=>{session().catch(()=>{})},15000)
export class ApiFailure extends Error {
  constructor(public code:string,message:string){super(message);this.name='ApiFailure'}
}
async function call<T>(path:string,init?:RequestInit):Promise<T>{
  if(invalidated)throw new Error('SESSION_CHANGED')
  await session()
  const response=await fetch(BASE+path,{...init,credentials:'same-origin',cache:'no-store',headers:{
    'Content-Type':'application/json','X-CSRF-Token':csrf,...(init?.headers||{})}})
  const body=await response.json()
  await session()
  if(!response.ok){
    const code=body?.error?.code||'REQUEST_FAILED'
    const descriptions:Record<string,string>={
      ERP_WRITE_DISABLED:'ERP 提交开关未开启，请完成接口配置后再提交',
      ERP_SOURCE_REQUIRED:'提交 ERP 需要使用 ERP 数据生成并重新审批建议',
      PROCUREMENT_DETAILS_REQUIRED:'请在生成建议前补齐供应商与采购入库仓库',
      PROCUREMENT_FIELDS_REQUIRED:'请在生成建议前明确填写 ERP 采购员、到货日、税率、运费和其他费用；没有费用也须手工填写 0',
      EXECUTION_RECONCILIATION_REQUIRED:'ERP 提交结果待确认，请读取已保存的结果并点击“核对提交结果”',
      PROPOSAL_STALE:'建议状态或审批有效期已变化，请重新生成并审批',
      SOURCE_CHANGED:'商品资料已更新，请重新查询当前商品，再查看补货建议。',
      SOURCE_STALE:'数据采集已过期，请回库存页刷新，再重新分析审批',
      ERP_FACTS_CHANGED:'提交前复核发现 ERP 库存、在途或采购条件变化，请重新计算并审批',
      ERP_RECHECK_FAILED:'ERP 提交前复核失败，尚未创建采购单，请恢复连接后重试',
      INVENTORY_CONTEXT_REQUIRED:'请先查询库存，打开具体商品的详情，再查看该店铺和仓库的补货建议',
      INVENTORY_ATTRIBUTION_REQUIRED:'店铺或仓库归属未知，请先核对并补齐',
      DATA_COMPLETION_CENTER_REQUIRED:'请在数据补录中心填写后，按当前店仓重新分析',
      ERP_SKU_CAPTURE_REQUIRED:'需要重新采集 ERP 数据，确认缺失字段后再人工补录',
      MANUAL_INPUTS_REQUIRED:'请补齐所有待填写字段',
      MANUAL_INPUT_OVERRIDE_DENIED:'来源已有有效数据，仅允许补填缺失或无效字段',
      MANUAL_INPUT_REASON_REQUIRED:'请填写补录依据或说明',
      MANUAL_INPUT_INVALID:'补录数值无效，请检查箱规、数量和天数',
    }
    throw new ApiFailure(code,descriptions[code]||errorText(code))
  }
  return body as T
}
function post(path:string,body:object={}){return {method:'POST',headers:{'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(body)}}
export const api={
  scanConfig:()=>call<InventoryConfig & {canCapture:boolean}>('/scan/config'),
  scan:(query:ScanQuery)=>call<ScanResult>('/scan',post('/scan',query)),
  listSkus:()=>call<SkuListResponse>('/skus'),overview:()=>call<Overview>('/overview'),
  health:()=>call<{status:string;provider:string}>('/health'),
  createAnalysis:(skuId:string,question?:string,inventoryContext?:InventoryContext|null)=>call<AnalysisView>('/analyses',post('/analyses',{skuId,...(question?{question}:{}),...(inventoryContext?{inventoryContext}:{})})),
  getAnalysis:(id:string)=>call<AnalysisView>('/analyses/'+id),getReport:(id:string)=>call<ReportEnvelope>('/analyses/'+id+'/report'),
  followup:(id:string,question:string)=>call<AnalysisView>('/analyses/'+id+'/followups',post('',{question})),
  completeInputs:(id:string,payload:{values:Record<string,string|number>;reason:string})=>call<AnalysisView>('/analyses/'+id+'/inputs',post('',payload)),
  createProposal:(id:string,payload:Record<string,unknown>)=>call<Proposal>('/analyses/'+id+'/proposals',post('',payload)),
  getProposal:(id:string)=>call<Proposal>('/proposals/'+encodeURIComponent(id)),
  approve:(id:string,_approver:string)=>call<Proposal>('/proposals/'+id+'/approve',post('')),
  reconcile:(id:string)=>call<Execution>('/proposals/'+id+'/reconcile',post('')),
  execute:(id:string)=>call<Execution>('/proposals/'+id+'/execute',post('')),
  logout:async(returnTo?:string)=>{await session();if(returnTo)sessionStorage.setItem('hub.replenishmentApprovalReturnTo',returnTo);const response=await fetch('/auth/logout',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrf}});if(!response.ok){sessionStorage.removeItem('hub.replenishmentApprovalReturnTo');throw new Error('退出登录未完成，请重试。')}channel?.postMessage({type:'identity-changed'});clearIdentity(returnTo)},
}
