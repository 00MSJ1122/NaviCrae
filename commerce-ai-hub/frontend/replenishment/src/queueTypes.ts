import type {InventoryRow} from './inventoryTypes'
import type {InventoryContext} from './stores/workbench'
export interface QueueRow extends InventoryRow {
  reason:string
  inventoryContext:InventoryContext
  approvalState:string
  approvalLabel:string
  proposal:null|{id:string;analysisId:string;state:string;sourceCurrent:boolean;analysisReadable:boolean;canApprove:boolean;canExecute:boolean}
}
export interface ScanQuery {
  dateFrom:string;dateTo:string;storeIds:string[];warehouseIds:string[];keyword:string;safetyDays:number;page:number;pageSize:number;approvalState:string
}
export interface ScanResult {
  items:QueueRow[]
  pagination:{page:number;pageSize:number;totalRows:number;hasMore:boolean}
  summary:{scannedRows:number;candidateRows:number;candidateSkus:number;pendingApproval:number;notSubmitted:number}
  permissions:{actorId:string;admin:boolean;create:boolean;approve:boolean;execute:boolean}
  scannedAt:string;capturedAt:string;salesWindow:{fromDate:string;toDate:string}
  freshness:{status:string;reason:string|null}
}
