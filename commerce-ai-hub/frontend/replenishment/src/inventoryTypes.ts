import {numberText} from './numberFormat'
export interface Metric { value: string | null; unit: string; status: 'KNOWN'|'ESTIMATED'|'MISSING'|'CONFLICT'|'NOT_APPLICABLE'|'UNCOMPUTABLE'; reason: string|null; sourceRefs: string[]; window: {fromDate:string;toDate:string}|null }
export interface Coverage {status:string;coverage:string;reason?:string|null}
export interface InventoryRow {
  id:string; sku:string; productId:string|null;productName:string|null;variantName:string|null;color:string|null;size:string|null;
  warehouseId:string|null;warehouseName:string|null;storeId:string;storeName?:string|null;supplierName:string|null;currency:string|null;unitCost?:string|null;
  salesNote?:string|null;metrics:Record<string,Metric>;gaps:string[];riskCodes:string[];riskLevel:string;advice:string[];sourceDataAsOf:string|null;sourceCoverage:Record<string,Coverage>
}
export interface InventoryQuery {productIds:string[];productName:string;skus:string[];colors:string[];sizes:string[];warehouseIds:string[];storeIds:string[];dateFrom:string;dateTo:string;forecastDays:number;safetyDays:number;leadDaysOverride:number|null;groupBy:'product'|'warehouse';riskOnly:boolean;page:number;pageSize:number}
export interface Snapshot {storeId:string;url?:string;evidenceUrl?:string;version:string}
export interface Freshness {status:string;reason:string|null;capturedAt:string|null;maxAgeMinutes:number}
export interface QuickTag {id:string;name:string;count?:number;updatedAt?:string|null}
export interface InventoryConfig {mappingRequired?:boolean;erpManageUrl?:string;freshness?:Freshness;stores:{id:string;name:string}[];sourceMode:string;datasetKind:string;defaultDateFrom:string;defaultDateTo:string;captureRequired:boolean;captureRequiredStoreIds?:string[];options:{quickTags?:{products:QuickTag[];colors:QuickTag[];sizes:QuickTag[];warehouses:QuickTag[]};products:{id:string;name:string}[];skus:string[];missingProductSkus?:string[];colors:string[];sizes:string[];warehouses:{id:string;name:string}[]};coverage?:Record<string,Record<string,Coverage>>;notices?:string[];stockObservedAt?:string;capturedAt?:string;snapshots?:Snapshot[]}
export interface InventoryResult {rows:InventoryRow[];relatedRows:InventoryRow[];pagination:{page:number;pageSize:number;totalRows:number;totalSkus:number;hasMore:boolean};summary:{metrics:Record<string,Metric>;rowCount:number;skuCount:number;riskCounts:Record<string,number>};source:{freshness?:Freshness;sourceMode:string;datasetKind:string;stockObservedAt:string;stockObservationRange?:{from:string;to:string};capturedAt:string;salesWindow:{fromDate:string;toDate:string};notices?:string[];resources:Record<string,Coverage>;snapshots?:Snapshot[]};metricDefinitions:Record<string,{label:string;formula:string;unit:string}>}
export function metricText(metric?:Metric,digits=4):string {
  if (!metric || metric.value === null) return metric?.status === 'NOT_APPLICABLE' ? '不适用' : metric?.status === 'UNCOMPUTABLE' ? '暂无法计算' : '未知'
  const text = metric.unit === 'date' ? metric.value : numberText(metric.value,digits)
  return text
}
export const riskLabel:Record<string,string>={DANGER:'危险 · 缺货风险',REPLENISH:'建议补货',WATCH:'关注',UNKNOWN:'来源不足',NORMAL:'正常'}
