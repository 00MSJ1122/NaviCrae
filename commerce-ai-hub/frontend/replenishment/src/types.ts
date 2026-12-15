export type TaskState = 'RUNNING' | 'DEGRADED' | 'SUCCEEDED' | 'FAILED' | 'BLOCKED' | 'CANCELLED'

export type ReportView = 'READY' | 'QUALITY_BLOCKED' | 'BLOCKED' | 'DEGRADED'

export type DataStatus = 'READY' | 'MISSING' | 'INVALID' | 'DENIED' | 'DEGRADED'

export interface SkuItem {
  sku: string
  warehouse: string
  available: string | null
  dailyDemand: string | null
}

export interface SkuListResponse {
  configuredCount?: number
  uncapturedSkus?: string[]
  snapshotId: string
  asOf: string | null
  mode: string
  capturedAt?: string | null
  providerMode: string
  model: string
  items: SkuItem[]
}

export interface OverviewRow {
  sku: string
  warehouse: string
  view: string
  quantity: string | null
  gaps: string[]
}

export interface Overview {
  total: number
  ready: number
  qualityBlocked: number
  blocked: number
  degraded: number
  needAction: number
  suggestedAmount: string
  provider: string
  classifier: string
  asOf: string | null
  items: OverviewRow[]
}

export interface Metric {
  code: string
  label: string
  value: string | null
  unit: string
  ruleVersion?: string
  evidenceIds?: string[]
  status?: string
}

export interface DailyRow {
  day: number
  inflow: string | null
  demand: string
  balance: string
  isShortage: boolean
}

export interface Quality {
  rate: string | null
  complaints: number | null
  matured: number | null
  threshold: string | null
  blocked: boolean
  gap: string | null
  defectRate: string | null
  inspected: number | null
  defective: number | null
  classifier: string
}

export interface Claim {
  text: string
  kind: string
  metricCode: string | null
  evidenceIds: string[]
}

export interface Gap {
  code: string
  required: string | null
  detail: string
  ownerSystem: string
}

export interface ActionView {
  eligible: boolean
  blocked: boolean
  blockReasons: string[]
  draftQuantity: string | null
  draftAmount: string | null
  currency: string
  decision: string
}

export interface EvidenceView {
  id: string
  source: string
  endpoint: string | null
  asOf: string | null
  hash: string | null
  note: string | null
}

export interface ModelView {
  provider: string
  degraded: boolean
  logicalCalls: number
  stopReason: string | null
}

export interface ReviewView {
  status: string
  note: string | null
}

export interface RuleBasis {
  title:string
  formula:string
  calculation:string
  source:string
  evidenceIds:string[]
  explanation?:string
  sourceDetail?:string
}

export interface DomainResult {
  ruleBasis?:RuleBasis[]
  inputFields?: InputField[]
  manualInputAudit?: ManualInputAudit | null
  skuId: string
  intent: string
  dataStatus: DataStatus
  metrics: Metric[]
  daily: DailyRow[]
  quality: Quality | null
  claims: Claim[]
  limitations: string[]
  gaps: Gap[]
  action: ActionView
  evidence: EvidenceView[]
  model: ModelView
  review: ReviewView
  view: ReportView
}

export interface Trace {
  steps: string[]
  metricRuns: number
  qualityRuns: number
  erpCalls: number
  logicalCalls: number
  modelStop: string | null
  elapsedMs: number
}

export interface ReportEnvelope {
  aiVerified: boolean
  providerMode: string
  sourceMode: string
  usageSummary: { currency: string; knownCost: string; realProviderSends: number }
  analysisId: string
  taskId: string | null
  state: TaskState
  result: DomainResult | null
  error: string | null
  trace: Trace | null
}

export interface TaskBrief {
  id: string
  analysisId: string
  kind: string
  state: TaskState
  stage: string | null
  error: string | null
  question: string | null
  elapsedMs: number | null
}

export interface DisplayContext {productName?:string;storeName?:string;warehouseName?:string;salesNote?:string}

export interface AnalysisView {
  displayContext?: DisplayContext
  id: string
  skuId?: string | null
  inventoryContext?: {storeId:string;warehouseId:string;sourceVersion:string;dateFrom:string;dateTo:string;safetyDays:number} | null
  sourceMode?: string
  snapshotId?: string
  capturedAt?: string | null
  businessAsOf?: string | null
  status: TaskState
  stage: string | null
  createdAt: string
  task: TaskBrief | null
  tasks: TaskBrief[]
  reportId: string | null
}

export interface Proposal {
  sourceCurrent?:boolean
  sourceError?:string|null
  inventoryContext?:AnalysisView["inventoryContext"]
  permissions?: {actorId:string;admin:boolean;approve:boolean;execute:boolean}
  storeId?:string
  warehouseId?:string|null
  inputFields?: InputField[]
  manualInputAudit?: ManualInputAudit | null
  sourceMode?: string
  execution?: Execution
  id: string
  analysisId: string
  sku: string
  state: string
  version: number
  quantity: string
  amount: string
  currency: string
  supplierName: string
  warehouseName: string
  plannedArrival: string | null
  purchaseUser?: string | null
  taxRate?: string | null
  freight?: string | null
  otherFee?: string | null
  snapshotHash: string
  parametersHash: string
  confirmedBy: string | null
  approvedBy: string | null
  createdAt: string
  expiresAt: string | null
}

export interface InputField {
  key: string
  label: string
  unit: string
  value: string | null
  status: 'READY' | 'MISSING' | 'INVALID'
  source: 'MANUAL' | 'SOURCE' | 'QUERY'
  required?: boolean
  impact?: string
  type?: 'text' | 'number'
}

export interface ManualInputAudit {
  values: Record<string, string | number>
  actorId: string
  filledAt: string
  reason: string
  sourceVersion: string
}

export interface Execution {
  phase?: string
  planId?: number | null
  planNo?: string | null
  executionKey: string
  state: string
  idempotent: boolean
  orderSn: string | null
  poId: number | null
  erpStatus: string | null
  approvalNo: string | null
  error: string | null
}
