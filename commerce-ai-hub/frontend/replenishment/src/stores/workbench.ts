import { defineStore } from 'pinia'
import { api } from '../api'
import {errorText} from '../presentation'
import type { Execution, Overview, Proposal, ReportEnvelope, SkuItem, TaskBrief } from '../types'
import {inventoryApi,InventoryFailure} from '../inventoryApi'
import type {InventoryResult} from '../inventoryTypes'
import type {QueueRow} from '../queueTypes'
export interface InventoryContext {storeId:string;warehouseId:string;sourceVersion:string;dateFrom:string;dateTo:string;safetyDays:number}

interface State {
  generation: number
  proposalGeneration: number
  uncapturedSkus: string[]
  skus: SkuItem[]
  snapshotId: string
  capturedAt: string | null
  displayContext: {productName?:string;storeName?:string;warehouseName?:string;salesNote?:string}
  inventoryContext: InventoryContext | null
  inventoryRequired: boolean
  asOf: string | null
  mode: string
  overview: Overview | null
  query: string
  warehouse: string
  selected: string | null
  analysisId: string | null
  state: string
  stage: string | null
  rounds: TaskBrief[]
  report: ReportEnvelope | null
  proposal: Proposal | null
  procurementDraft: Proposal | null
  execution: Execution | null
  actionBusy: boolean
  askBusy: boolean
  error: string | null
  loadingSku: string | null
}

export const useWorkbench = defineStore('workbench', {
  state: (): State => ({
    generation: 0,
    proposalGeneration: 0,
    skus: [],
    uncapturedSkus: [],
    snapshotId: '',
    capturedAt: null,
    inventoryContext: null,
    displayContext: {},
    inventoryRequired: false,
    asOf: null,
    mode: '',
    overview: null,
    query: '',
    warehouse: '',
    selected: null,
    analysisId: null,
    state: 'IDLE',
    stage: null,
    rounds: [],
    report: null,
    proposal: null,
    procurementDraft: null,
    execution: null,
    actionBusy: false,
    askBusy: false,
    error: null,
    loadingSku: null,
  }),
  getters: {
    result: (state) => state.report?.result ?? null,
    trace: (state) => state.report?.trace ?? null,
    busy: (state) => state.actionBusy,
    warehouses: (state) => Array.from(new Set(state.skus.map((item) => item.warehouse))),
    visibleSkus: (state) => {
      const keyword = state.query.trim().toLowerCase()
      return state.skus.filter((item) => {
        const hitWarehouse = !state.warehouse || item.warehouse === state.warehouse
        const hitKeyword = !keyword || item.sku.toLowerCase().includes(keyword)
        return hitWarehouse && hitKeyword
      })
    },
    badgeOf: (state) => {
      return (sku: string) => state.overview?.items.find((row) => row.sku === sku) ?? null
    },
  },
  actions: {
    async openQueueRow(row:QueueRow) {
      const generation=this.generation+1
      this.$reset();this.generation=generation
      this.inventoryContext={...row.inventoryContext}
      this.displayContext={productName:row.productName||undefined,storeName:row.storeName||undefined,warehouseName:row.warehouseName||undefined}
      this.selected=row.sku
      this.asOf=row.sourceDataAsOf
      if(row.proposal){
        let expectedGeneration=generation
        if(row.proposal.sourceCurrent&&row.proposal.analysisReadable){
          expectedGeneration=generation+1
          await this.resumeAnalysis(row.proposal.analysisId)
        }
        if(this.generation!==expectedGeneration)return
        await this.loadProposal(row.proposal.id)
      }else await this.select(row.sku)
    },
    async reanalyzeCurrent(currentContext?:InventoryContext) {
      const previous=this.proposal||this.procurementDraft,context=currentContext||this.inventoryContext,sku=this.selected
      if(!context||!sku)return
      const generation=++this.generation
      this.actionBusy=true;this.error=null
      try {
        const cfg=await inventoryApi.config()
        if(generation!==this.generation)return
        const request={productIds:[],productName:'',skus:[sku],colors:[],sizes:[],warehouseIds:[context.warehouseId],storeIds:[context.storeId],dateFrom:context.dateFrom,dateTo:context.dateTo,forecastDays:30,safetyDays:context.safetyDays,leadDaysOverride:null,groupBy:'product' as const,riskOnly:false,page:1,pageSize:50}
        const capture=()=>inventoryApi.capture({dateFrom:context.dateFrom,dateTo:context.dateTo,storeIds:[context.storeId]})
        let captured=false
        if(cfg.sourceMode==='erp-readonly'&&(cfg.freshness?.status==='STALE'||cfg.captureRequiredStoreIds?.includes(context.storeId))){await capture();captured=true}
        if(generation!==this.generation)return
        let data:InventoryResult
        try{data=await inventoryApi.query(request)}catch(e){
          if(captured||!(e instanceof InventoryFailure)||!['INVENTORY_CAPTURE_REQUIRED','INVENTORY_WINDOW_CAPTURE_REQUIRED'].includes(e.code))throw e
          await capture();if(generation!==this.generation)return;data=await inventoryApi.query(request)
        }
        if(generation!==this.generation)return
        const row=data.rows.find(r=>r.sku===sku&&r.storeId===context.storeId&&r.warehouseId===context.warehouseId)
        if(!row)throw new Error('当前商品的店铺或仓库归属已变化，请返回库存查询后重新选择。')
        this.inventoryContext={...context,sourceVersion:data.source.snapshots?.find(s=>s.storeId===context.storeId)?.version||'',dateFrom:data.source.salesWindow.fromDate,dateTo:data.source.salesWindow.toDate}
        this.displayContext={productName:row.productName||undefined,storeName:row.storeName||cfg.stores.find(s=>s.id===context.storeId)?.name,warehouseName:row.warehouseName||undefined,salesNote:row.salesNote||undefined}
        this.capturedAt=data.source.capturedAt;this.asOf=data.source.stockObservedAt;this.mode=data.source.sourceMode;this.snapshotId=this.inventoryContext.sourceVersion.slice(0,12)
        this.skus=[{sku,warehouse:row.warehouseName||row.warehouseId!,available:row.metrics.available?.value??null,dailyDemand:row.metrics.dailyDemand?.value??null}]
        this.procurementDraft=previous
        await this.select(sku)
      }catch(err){if(generation===this.generation)this.error=errorText(err)}
      finally{if(generation===this.generation)this.actionBusy=false}
    },
    async bootstrap() {
      const generation = ++this.generation
      window.addEventListener("hub-session-invalid", () => { const g=this.generation+1; this.$reset(); this.generation=g })
      const params = new URLSearchParams(location.search)
      if (params.get('analysisId')) {
        await this.resumeAnalysis(params.get('analysisId')!)
        if (params.get('proposalId') && this.analysisId === params.get('analysisId')) await this.loadProposal(params.get('proposalId')!)
        return
      }
      if (params.get('proposalId')) {
        await this.loadProposal(params.get('proposalId')!)
        return
      }
      if (params.get('store') && params.get('warehouse') && params.get('sku')) {
        const cfg = await inventoryApi.config(), sid = params.get('store')!
        if (generation !== this.generation) return
        const data = await inventoryApi.query({productIds:[],productName:'',skus:[params.get('sku')!],colors:[],sizes:[],warehouseIds:[params.get('warehouse')!],storeIds:[sid],dateFrom:params.get('from')||cfg.defaultDateFrom,dateTo:params.get('to')||cfg.defaultDateTo,forecastDays:30,safetyDays:Number(params.get('safety')??7),leadDaysOverride:null,groupBy:'product',riskOnly:false,page:1,pageSize:50})
        if (generation !== this.generation) return
        const row = data.rows.find(r=>r.storeId===sid&&r.warehouseId===params.get('warehouse'))
        if(!row)throw new Error('当前 SKU 店仓归属不存在，请返回库存查询')
        this.inventoryContext={storeId:sid,warehouseId:row.warehouseId!,sourceVersion:data.source.snapshots?.find(s=>s.storeId===sid)?.version||'',dateFrom:data.source.salesWindow.fromDate,dateTo:data.source.salesWindow.toDate,safetyDays:Number(params.get('safety')??7)}
        this.displayContext={productName:row.productName||undefined,storeName:row.storeName||cfg.stores.find(s=>s.id===sid)?.name,warehouseName:row.warehouseName||undefined,salesNote:row.salesNote||undefined}
        this.capturedAt=data.source.capturedAt;this.mode=data.source.sourceMode;this.snapshotId=this.inventoryContext.sourceVersion.slice(0,12);this.asOf=data.source.stockObservedAt
        this.skus=[{sku:row.sku,warehouse:row.warehouseName||row.warehouseId!,available:row.metrics.available?.value??null,dailyDemand:row.metrics.dailyDemand?.value??null}]
        await this.select(row.sku)
        return
      }
      if (document.body.dataset.inventoryContextRequired === 'true') {
        this.inventoryRequired = true
        this.mode = 'ERP 业务数据'
        this.state = 'IDLE'
        return
      }
      const data = await api.listSkus()
      if (generation !== this.generation) return
      this.inventoryContext = null
      this.skus = data.items
      this.uncapturedSkus = data.uncapturedSkus ?? []
      this.snapshotId = data.snapshotId
      this.asOf = data.asOf
      this.capturedAt = data.capturedAt ?? null
      this.mode = (data.mode === 'fixture' ? '演示数据' : 'ERP 数据快照')
      this.loadOverview()
      if (!this.selected && data.items.length) {
        const wanted = new URLSearchParams(window.location.search).get('sku')
        const hit = data.items.find((item) => item.sku === wanted)
        await this.select(hit ? hit.sku : data.items[0].sku)
      }
    },
    async loadOverview() {
      try {
        this.overview = await api.overview()
      } catch (err) {
        this.error = errorText(err)
      }
    },
    async resumeAnalysis(id: string) {
      const generation = ++this.generation
      ++this.proposalGeneration
      this.analysisId = id
      this.error = null
      this.report = null
      this.proposal = null
      this.execution = null
      this.state = 'RUNNING'
      try {
        const analysis = await api.getAnalysis(id)
        if (generation !== this.generation) return
        this.selected = analysis.skuId ?? null
        this.inventoryContext = analysis.inventoryContext ?? null
        this.displayContext = analysis.displayContext ?? {}
        this.snapshotId = analysis.snapshotId ?? ''
        this.asOf = analysis.businessAsOf ?? null
        this.capturedAt = analysis.capturedAt ?? null
        this.mode = analysis.sourceMode === 'fixture' ? '演示数据（fixture）' : 'ERP 数据快照'
        this.skus = analysis.skuId ? [{sku:analysis.skuId,warehouse:analysis.inventoryContext?.warehouseId ?? '历史分析',available:null,dailyDemand:null}] : []
        this.loadingSku = analysis.skuId ?? null
        await this.waitForTerminal(id, generation)
        if (generation !== this.generation) return
        await this.loadReport(id, generation)
      } catch (err) {
        if (generation !== this.generation) return
        this.error = errorText(err)
        this.state = 'FAILED'
      } finally {
        if (generation === this.generation) this.loadingSku = null
      }
    },
    async select(sku: string) {
      const generation = ++this.generation
      ++this.proposalGeneration
      this.analysisId = null
      this.askBusy = false
      this.actionBusy = false
      this.selected = sku
      this.error = null
      this.proposal = null
      this.execution = null
      this.report = null
      this.rounds = []
      this.loadingSku = sku
      this.state = 'RUNNING'
      this.stage = 'SNAPSHOT'
      try {
        const analysis = await api.createAnalysis(sku, undefined, this.inventoryContext)
        if (generation !== this.generation) return
        this.analysisId = analysis.id
        const settled = await this.waitForTerminal(analysis.id, generation)
        if (generation !== this.generation) return
        this.rounds = settled.tasks ?? []
        await this.loadReport(analysis.id, generation)
      } catch (err) {
        if (generation !== this.generation) return
        this.error = errorText(err)
        this.state = 'FAILED'
      } finally {
        if (generation === this.generation) this.loadingSku = null
      }
    },
    async waitForTerminal(analysisId: string, generation: number) {
      for (let attempt = 0; attempt < 180; attempt += 1) {
        const analysis = await api.getAnalysis(analysisId)
        if (generation !== this.generation || analysisId !== this.analysisId) return analysis
        this.state = analysis.status
        this.stage = analysis.stage
        this.rounds = analysis.tasks ?? []
        if (analysis.status !== 'RUNNING') return analysis
        await new Promise((resolve) => setTimeout(resolve, 700))
      }
      throw new Error('TIMEOUT: 分析尚未结束，请稍后重试查询')
    },
    async loadReport(analysisId: string, generation: number) {
      const report = await api.getReport(analysisId)
      if (generation !== this.generation || analysisId !== this.analysisId) return
      this.report = report
      this.state = this.report.state
      this.stage = this.report.trace?.steps?.at(-1) ?? null
      window.dispatchEvent(new Event('hub-business-changed'))
    },
    async ask(question: string) {
      if (!this.analysisId || !question.trim()) return
      const generation = this.generation
      const parentId = this.analysisId
      this.askBusy = true
      this.error = null
      try {
        const next = await api.followup(parentId, question)
        if (generation !== this.generation || this.analysisId !== parentId) return
        this.analysisId = next.id
        this.proposal = null
        this.execution = null
        this.report = null
        const settled = await this.waitForTerminal(next.id, generation)
        this.rounds = settled.tasks ?? []
        await this.loadReport(next.id, generation)
      } catch (err) {
        if (generation !== this.generation) return
        this.error = errorText(err)
      } finally {
        if (generation === this.generation) this.askBusy = false
      }
    },
    async completeInputs(payload: { values: Record<string, string | number>; reason: string }) {
      if (!this.analysisId || this.proposal) return
      const generation = this.generation, parentId = this.analysisId
      this.actionBusy = true
      this.error = null
      try {
        const next = await api.completeInputs(parentId, payload)
        if (generation !== this.generation || parentId !== this.analysisId) return
        this.analysisId = next.id
        this.report = null
        this.execution = null
        this.state = 'RUNNING'
        const settled = await this.waitForTerminal(next.id, generation)
        if (generation !== this.generation) return
        this.rounds = settled.tasks ?? []
        await this.loadReport(next.id, generation)
      } catch (err) {
        if (generation === this.generation) this.error = errorText(err)
      } finally {
        if (generation === this.generation) this.actionBusy = false
      }
    },
    async createProposal(procurement: Record<string, string | number>) {
      if (!this.analysisId) return
      const g = this.generation, aid = this.analysisId, pg = ++this.proposalGeneration
      this.actionBusy = true
      try {
        const proposal = await api.createProposal(aid, Object.fromEntries(Object.entries(procurement).map(([key, value]) => [key, String(value).trim()]).filter(([, value]) => value)))
        if (g === this.generation && pg === this.proposalGeneration && aid === this.analysisId) { this.proposal = proposal; this.execution = null; window.dispatchEvent(new Event('hub-business-changed')) }
      } catch (err) { if (g === this.generation && pg === this.proposalGeneration) this.error = errorText(err) }
      finally { if (g === this.generation && pg === this.proposalGeneration) this.actionBusy = false }
    },
    async loadProposal(id: string) {
      const pg = ++this.proposalGeneration, g = this.generation
      this.proposal = null; this.execution = null; this.actionBusy = true
      try { const p = await api.getProposal(id.trim()); if (g === this.generation && pg === this.proposalGeneration) { this.proposal = p; this.execution = p.execution ?? null; this.selected=p.sku
        if(p.inventoryContext)this.inventoryContext=p.inventoryContext
        if(p.sourceCurrent===false)this.error=errorText(p.sourceError||'SOURCE_CHANGED')
      } }
      catch (err) { if (g === this.generation && pg === this.proposalGeneration) this.error = errorText(err) }
      finally { if (g === this.generation && pg === this.proposalGeneration) this.actionBusy = false }
    },
    async approve(approver: string) { await this.proposalAction('approve', approver) },
    async execute() { await this.proposalAction('execute') },
    async reconcile() { await this.proposalAction('reconcile') },
    async proposalAction(kind: 'approve' | 'execute' | 'reconcile', approver = '') {
      if (!this.proposal) return
      const id = this.proposal.id, pg = this.proposalGeneration, g = this.generation
      this.actionBusy = true; this.error = null
      const current = () => g === this.generation && pg === this.proposalGeneration && this.proposal?.id === id
      try {
        if (kind === 'approve') { const p = await api.approve(id, approver); if (current()) this.proposal = p }
        else { const receipt = await api[kind](id); if (current()) this.execution = receipt; const p = await api.getProposal(id); if (current()) this.proposal = p }
      } catch (err) { if (current()) { this.error = errorText(err); try { const p = await api.getProposal(id); if (current()) { this.proposal = p; this.execution = p.execution ?? null } } catch {} } }
      finally { if (current()) { this.actionBusy = false; window.dispatchEvent(new Event('hub-business-changed')) } }
    },
  },
})
