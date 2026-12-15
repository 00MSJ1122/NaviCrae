<script setup lang="ts">
import {label,readable,timeText,errorText} from '../presentation'
import {api} from '../api'
import {amountText,numberText} from '../numberFormat'
import {computed,ref,watch} from 'vue'
import type {DomainResult,Execution,Proposal} from '../types'
const props=withDefaults(defineProps<{result:DomainResult|null;proposal:Proposal|null;execution:Execution|null;busy:boolean;scoped?:boolean;initializing?:boolean;storeName?:string;reviewRequired?:boolean;embedded?:boolean;canApprove?:boolean;canExecute?:boolean;canCreate?:boolean;procurementDraft?:Proposal|null}>(),{canApprove:undefined,canExecute:undefined,canCreate:undefined})
const emit=defineEmits<{propose:[procurement:Record<string,string|number>];approve:[approver:string];execute:[];reconcile:[];loadProposal:[id:string]}>()
const supplierName=ref(''),warehouseName=ref(''),plannedArrival=ref(''),purchaseUser=ref(''),taxRate=ref<string|number>(''),freight=ref<string|number>(''),otherFee=ref<string|number>(''),proposalId=ref('')
const switchingAccount=ref(false),switchError=ref('')
const ownProposal=computed(()=>!!props.proposal?.permissions&&!props.proposal.permissions.admin&&props.proposal.confirmedBy===props.proposal.permissions.actorId)
const accountChangeRequired=computed(()=>ownProposal.value||props.proposal?.permissions?.approve===false)
const approvalBlockReason=computed(()=>{
  const p=props.proposal
  if(!p)return ''
  if(props.busy)return props.initializing?'正在读取审批资料，请稍候。':'正在处理，请稍候。'
  if(props.reviewRequired||p.sourceCurrent===false)return '建议资料已更新，请先按最新库存重新测算，再提交审批。'
  if(p.state!=='PENDING_APPROVAL')return p.state==='APPROVED'?'此建议已审批通过。':'当前建议状态不能审批，请核对处理状态。'
  if(ownProposal.value)return '这条建议由当前账号创建，需由另一位有审批权限的员工审批。'
  if(p.permissions?.approve===false)return '当前账号没有审批权限，请切换至同店铺的审批账号。'
  if(props.canApprove===false)return '当前账号暂不能审批此建议，请刷新清单后核对权限和资料。'
  return ''
})
const executionDisabled=computed(()=>props.busy||props.reviewRequired||props.proposal?.sourceCurrent===false||props.proposal?.state!=='APPROVED'||!!props.execution||props.canExecute===false||props.proposal?.permissions?.execute===false)
async function switchApprover(){
  if(!props.proposal)return
  switchingAccount.value=true;switchError.value=''
  try{await api.logout('/workbench/replenishment?'+new URLSearchParams({proposalId:props.proposal.id}).toString())}
  catch(e){switchError.value=errorText(e);switchingAccount.value=false}
}
const action=computed(()=>props.result?.action)
const sourceField=(key:string)=>props.result?.inputFields?.find(f=>f.key===key)?.value??''
watch(()=>[props.result,props.procurementDraft],()=>{supplierName.value=sourceField('supplierName');warehouseName.value=sourceField('warehouse');const p=props.procurementDraft;plannedArrival.value=p?.plannedArrival||'';purchaseUser.value=p?.purchaseUser||'';taxRate.value=p?.taxRate==null?'':String(Number(p.taxRate)*100);freight.value=p?.freight??'';otherFee.value=p?.otherFee??''},{immediate:true})
function propose(){emit('propose',{supplierName:supplierName.value,warehouseName:warehouseName.value,plannedArrival:plannedArrival.value,purchaseUser:purchaseUser.value,taxRate:taxRate.value===''?'':String(Number((Number(taxRate.value)/100).toFixed(8))),freight:freight.value,otherFee:otherFee.value})}
function percent(value?:string|null){return value==null?'待确认':numberText(Number(value)*100,4)+'%'}
</script>
<template>
  <section class="card panel">
    <header><h3>采购与审批</h3><span class="state" v-if="proposal">{{label(proposal.state)}}</span></header>
    <details v-if="!embedded" class="lookup" :open="!result&&!proposal"><summary>按编号读取建议</summary><div class="lookup-row"><input v-model="proposalId" aria-label="建议编号" placeholder="输入建议编号"/><button :disabled="initializing||busy||!proposalId.trim()" @click="emit('loadProposal',proposalId)">读取</button></div></details>
    <p v-if="!result&&!proposal" class="muted">{{initializing?'正在准备此商品的分析与审批资料…':'当前暂没有可处理的建议。'}}</p>
    <div v-if="proposal||action" class="totals"><div><span>建议数量 · 件</span><strong>{{numberText(proposal?.quantity??action?.draftQuantity)}}</strong></div><div><span>采购金额 · {{label(proposal?.currency??action?.currency)}}</span><strong>{{amountText(proposal?.amount??action?.draftAmount)}}</strong></div></div>
    <template v-if="result&&!proposal">
      <p v-if="procurementDraft" class="review-notice">已按最新资料重新测算，并保留原建议的到货日、采购负责人和费用。请核对后生成新建议，原建议保留供查阅。</p>
      <div class="kv"><span>处理建议</span><strong>{{label(action?.decision)}}</strong></div>
      <ul v-if="action?.blockReasons?.length" class="reasons"><li v-for="reason in action.blockReasons" :key="reason">{{readable(reason)}}</li></ul>
      <form class="procurement-form" @submit.prevent="propose"><div class="form-grid">
        <label class="field wide"><span>供应商</span><input v-model="supplierName" :disabled="busy||scoped" :placeholder="sourceField('supplierName')||'留空采用来源资料'"/></label>
        <label class="field wide"><span>采购入库仓库</span><input v-model="warehouseName" :disabled="busy||scoped" :placeholder="sourceField('warehouse')||'留空采用来源资料'"/></label>
        <label class="field"><span>预计到货日</span><input v-model="plannedArrival" :disabled="busy" :required="scoped" type="date"/></label>
        <label class="field"><span>采购负责人</span><input v-model.trim="purchaseUser" :disabled="busy" :required="scoped" placeholder="填写 ERP 中的采购员"/></label>
        <label class="field"><span>税率（%）</span><input v-model="taxRate" :disabled="busy" :required="scoped" type="number" min="0" max="100" step="any" placeholder="13% 填 13，无税填 0"/></label>
        <label class="field"><span>运费</span><input v-model="freight" :disabled="busy" :required="scoped" type="number" min="0" step="any" placeholder="无运费填 0"/></label>
        <label class="field"><span>其他费用</span><input v-model="otherFee" :disabled="busy" :required="scoped" type="number" min="0" step="any" placeholder="无其他费用填 0"/></label>
      </div>
      <p class="muted">请核对供应商、到货日和采购负责人；费用为零时填写 0。建议将由当前登录员工确认。</p>
      <button class="primary" type="submit" :disabled="busy||reviewRequired||!action?.eligible||canCreate===false">生成补货建议</button></form>
    </template>
    <div v-if="proposal" class="proposal" data-testid="frozen-proposal">
      <p v-if="reviewRequired||proposal.sourceCurrent===false" class="review-notice">这条建议依据的资料需要重新核对。请先重新查询商品并分析，再继续审批。</p>
      <div class="kv"><span>商品</span><strong>{{proposal.sku}}</strong></div>
      <div class="kv"><span>供应商</span><strong>{{proposal.supplierName}}</strong></div>
      <div class="kv"><span>入库仓库</span><strong>{{proposal.warehouseName}}</strong></div>
      <div class="procurement-grid"><div><span>预计到货</span><strong>{{proposal.plannedArrival??'未指定'}}</strong></div><div><span>采购负责人</span><strong>{{proposal.purchaseUser??'待补齐'}}</strong></div><div><span>税率</span><strong>{{percent(proposal.taxRate)}}</strong></div><div><span>运费 / 其他费</span><strong>{{amountText(proposal.freight)}} / {{amountText(proposal.otherFee)}}</strong></div></div>
      <details class="details"><summary>建议明细与填写说明</summary><div class="kv"><span>建议编号</span><strong>{{proposal.id}}</strong></div><div class="kv"><span>数据来源</span><strong>{{proposal.sourceMode==='erp-readonly'?'ERP 业务数据':'演示数据'}}</strong></div><div v-if="proposal.warehouseId" class="kv"><span>店铺 / 仓库</span><strong>{{storeName||"当前授权店铺"}} / {{proposal.warehouseName}}</strong></div><div v-for="field in proposal.inputFields?.filter(f=>f.source==='MANUAL')" :key="field.key" class="kv"><span>{{field.label}}</span><strong>{{field.type==='number'?numberText(field.value):field.value}} {{field.unit}}</strong></div><p v-if="proposal.manualInputAudit" class="muted">{{timeText(proposal.manualInputAudit.filledAt)}} · {{proposal.manualInputAudit.reason}}</p></details>
      <p class="muted">{{proposal.permissions?.admin?'请核对本页商品、数量和采购条件，管理员可直接审批。':'请核对本页商品、数量和采购条件，再交由另一位有权限的员工审批。'}}</p>
      <div v-if="proposal.state==='PENDING_APPROVAL'&&approvalBlockReason&&!busy" class="approval-notice" role="status" data-testid="approval-block-reason"><p>{{approvalBlockReason}}</p><button v-if="accountChangeRequired&&!reviewRequired" :disabled="switchingAccount" @click="switchApprover">{{switchingAccount?'正在切换…':'切换审批账号'}}</button><p v-if="accountChangeRequired&&!reviewRequired">切换后将返回这条建议，请使用另一位审批员工的账号登录。</p></div>
      <p v-if="switchError" class="reasons" role="alert">{{switchError}}</p>
      <div class="actions"><button :disabled="!!approvalBlockReason||switchingAccount" :title="approvalBlockReason||undefined" @click="emit('approve','')">审批通过</button><button class="primary" :disabled="executionDisabled||switchingAccount" @click="emit('execute')">提交 ERP</button></div>
      <p v-if="proposal.state==='APPROVED'&&(canExecute===false||proposal.permissions?.execute===false)" class="muted">当前账号没有提交 ERP 权限，请由有执行权限的员工提交。</p>
      <button v-if="proposal.state==='EXECUTING'" :disabled="busy" @click="emit('reconcile')">核对提交结果</button>
      <p class="muted">审批后可提交 ERP，提交前会重新核验来源数据及采购条件。</p>
    </div>
    <div v-if="execution" class="receipt"><div class="kv"><span>提交结果</span><strong>{{label(execution.state)}}{{execution.idempotent?'（已提交过，无需重复提交）':''}}</strong></div><div class="kv"><span>采购计划号</span><strong>{{execution.planNo??'—'}}</strong></div><div class="kv"><span>采购单号</span><strong>{{execution.orderSn??'—'}}</strong></div><div class="kv"><span>ERP 状态</span><strong>{{label(execution.erpStatus)}}</strong></div><div class="kv"><span>审批号</span><strong>{{execution.approvalNo??'—'}}</strong></div><p v-if="execution.state!=='SUCCEEDED'" class="muted">结果待核对，请使用核对提交结果。</p></div>
  </section>
</template>
<style scoped>
.approval-notice{background:#fff7e6;border:1px solid #ecd6aa;border-radius:5px;padding:10px 12px;color:#785313;font-size:13px;line-height:1.7;display:flex;flex-direction:column;align-items:flex-start;gap:8px}.approval-notice p{margin:0}.approval-notice button{font-size:13px;padding:6px 10px;background:#fff}
.review-notice{background:#fff5de;border:1px solid #ebd099;color:#785313;padding:10px;font-size:13px;line-height:1.6;margin:0;border-radius:4px}.panel{padding:16px;display:flex;flex-direction:column;gap:12px;min-width:0}header{display:flex;align-items:center;justify-content:space-between;gap:8px}h3{font-size:14px;margin:0}.state{font-size:13px;background:#fff6e5;color:#b58237;padding:4px 8px;border-radius:4px}.lookup summary,.details summary{font-size:13px;color:#506b88;cursor:pointer}.lookup-row{display:flex;gap:6px;margin-top:8px}.lookup-row input{min-width:0}.lookup-row button{flex-shrink:0}.totals{display:grid;grid-template-columns:1fr 1.3fr;gap:10px;background:#f2f7fd;border:1px solid #e0eaf6;border-radius:5px;padding:12px}.totals span{display:block;font-size:13px;color:#506b88}.totals strong{display:block;color:#24578b;font-size:20px;line-height:1.35;margin-top:5px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.kv{display:flex;justify-content:space-between;gap:10px;font-size:13px;align-items:start}.kv>span{flex:0 0 68px;color:var(--muted)}.kv strong{text-align:right;min-width:0;overflow-wrap:anywhere;font-weight:500}.procurement-form{display:flex;flex-direction:column;gap:12px}.form-grid,.procurement-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.wide{grid-column:1/-1}.field{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}.field input{min-width:0;font-size:13px}.muted{font-size:13px;line-height:1.7;color:var(--muted);margin:0}.reasons{font-size:13px;color:var(--danger);margin:0;padding-left:16px}.proposal,.receipt{display:flex;flex-direction:column;gap:12px}.procurement-grid{border-top:1px solid #edf1f6;border-bottom:1px solid #edf1f6;padding:12px 0}.procurement-grid span{font-size:13px;color:var(--muted);display:block;margin-bottom:4px}.procurement-grid strong{font-size:13px;font-weight:500;display:block;overflow-wrap:anywhere}.details .kv{margin-top:9px}.actions{display:grid;grid-template-columns:1fr 1fr;gap:8px}.receipt{border-top:1px dashed var(--border);padding-top:12px}
</style>
