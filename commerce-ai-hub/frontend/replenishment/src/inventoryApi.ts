import {errorText} from './presentation'
import type { InventoryConfig, InventoryQuery, InventoryResult } from './inventoryTypes'
let identity = '', csrf = '', invalidated = false
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('cx-session') : null
function invalidate() { invalidated=true; window.dispatchEvent(new Event('hub-session-invalid')); location.replace('/login') }
channel?.addEventListener('message', invalidate)
async function session() {
  if(invalidated) throw new Error('SESSION_CHANGED')
  const response=await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'})
  if(!response.ok){invalidate();throw new Error('SESSION_REQUIRED')}
  const body=await response.json(), current=JSON.stringify(body.identity)+body.csrfToken
  if(identity && identity!==current){invalidate();throw new Error('SESSION_CHANGED')}
  identity=current;csrf=body.csrfToken
}
window.addEventListener('focus',()=>{session().catch(()=>{})})
setInterval(()=>{session().catch(()=>{})},15000)
export class InventoryFailure extends Error {
  constructor(public code:string){super(errorText(code));this.name='InventoryFailure'}
}
async function call<T>(path:string, body?:object):Promise<T> {
  await session()
  const response=await fetch('/api/v1/replenishment/inventory'+path,{method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},...(body?{body:JSON.stringify(body)}:{})})
  const data=await response.json()
  await session()
  if(!response.ok)throw new InventoryFailure(data?.error?.code || 'INVENTORY_REQUEST_FAILED')
  return data
}
export const inventoryApi={config:()=>call<InventoryConfig>('/config'),query:(q:InventoryQuery)=>call<InventoryResult>('/query',q),capture:(q:Pick<InventoryQuery,'dateFrom'|'dateTo'|'storeIds'>)=>call('/capture',q),center:(q:object)=>call('/completion-center',q),complete:(q:object)=>call('/completions',q),attribute:(q:object)=>call('/attributions',q)}
