// Business wording shared by the desktop views. Transport values remain unchanged.
export const labels:Record<string,string>={
  PENDING_APPROVAL:'待审批',EXECUTING:'提交中',EXECUTED:'已提交',PLAN_CREATED:'采购计划已创建',ORDER_CREATED:'采购单已创建',APPROVAL_SUBMITTED:'已提交 ERP 审批',ALLOW:'可执行',DENY:'暂不可执行',CREATE_PURCHASE_DRAFT:'可生成采购建议',RULES_ONLY:'规则测算',NOT_APPLICABLE:'不适用',UNCOMPUTABLE:'暂无法计算',CREATE_DRAFT:'可生成建议',ELIGIBLE:'可生成建议',NOT_ELIGIBLE:'条件未满足',SUFFICIENT:'数据齐备',INSUFFICIENT:'数据不足',
  KNOWN:'已核实',ESTIMATED:'估算',MISSING:'待补充',CONFLICT:'存在冲突',READY:'已齐全',
  AVAILABLE:'可用',UNAVAILABLE:'未接入',COMPLETE:'完整',PARTIAL:'部分覆盖',UNKNOWN:'未知',
  PENDING:'等待处理',RUNNING:'处理中',SUCCEEDED:'已完成',DEGRADED:'待复核',BLOCKED:'暂不可执行',FAILED:'处理失败',
  PASS:'通过',PASSED:'通过',APPROVED:'已审批',REJECTED:'未通过',NEEDS_REVIEW:'待复核',VALID:'有效',INVALID:'无效',
  REPLENISHMENT:'补货分析',REPLENISH:'建议补货',NO_REPLENISH:'暂无补货需求',NO_ACTION:'暂无待办',
  products:'商品资料',warehouses:'仓库资料',inventory:'库存',sales:'期间销量',arrivals:'预计到货',
  batches:'库存批次',losses:'损耗',history:'历史库存',inbounds:'入库',quality:'质检',purchase:'采购单',transfer:'调拨单',
  stock:'总库存',available:'可售库存',reserved:'预留库存',frozen:'冻结库存',unsellable:'不可售库存',inTransit:'在途库存',
  salesQty:'期间销量',dailyDemand:'日均需求',forecastQty:'预测销量',coverDays:'库存覆盖天数',stockoutDate:'预计售罄日',
  leadDays:'采购交期',safetyDays:'安全天数',moq:'最小起订量',pack:'装箱数量',targetStock:'目标库存',
  existingSupply:'有效在途',netGap:'净缺口',replenishmentQty:'建议补货量',suggestedOrderDate:'建议下单日',latestOrderDate:'最迟下单日',
  loss:'期间损耗',ageDays:'库龄',sellThrough:'售罄率',turnover:'库存周转率',defectRate:'不良率',unitCost:'采购单价',supplierName:'供应商',currency:'币种',
  SKU:'商品货号',ETA:'预计到货时间',MOQ:'最小起订量',VOC:'客户反馈',
  quantity:'数量',piece:'件',pieces:'件',box:'箱',day:'天',days:'天',ratio:'比率',date:'日期',CNY:'人民币',USD:'美元',EUR:'欧元',GBP:'英镑',JPY:'日元',
  STOCKOUT:'当前缺货',STOCKOUT_BEFORE_LEAD:'交期内存在缺货风险',QUALITY_BLOCKED:'质量待放行',NET_GAP:'存在补货缺口',
  LATE_ARRIVAL:'到货晚于预计售罄',OVERDUE_ARRIVAL:'到货已逾期',UNKNOWN_ARRIVAL_ETA:'到货时间待确认',
  AGED_STOCK:'库龄偏高',OVERSTOCK:'库存偏多',REQUIRED_SOURCE_MISSING:'必要来源不完整',ORDER_OVERDUE:'下单窗口已逾期',
  PRODUCT_METADATA_CONFLICT:'商品资料存在冲突',REQUIRED_INPUT_MISSING:'必要数据待补充',
  DEMO_A:'当前员工',DEMO_B:'当前员工',DEMO_APPROVER:'当前审批人',
  'erp-readonly':'ERP 业务数据',fixture:'本地演示资料',SYNTHETIC_FIXTURE:'合成演示数据',SYNTHETIC_TEACHING:'教学演示数据',
}
export function label(value:unknown,fallback='待核实'):string{return labels[String(value)]||(/^[A-Z][A-Z0-9_]+$/.test(String(value))?fallback:String(value??fallback))}
export function readable(value:unknown):string{
  if(value===null||value===undefined)return ''
  let text=String(value)
  // API errors, hashes and JSON are not business explanations.
  if(/^[\s]*[\[{]/.test(text))return '资料已读取，请查看业务明细。'
  text=text.replace(/\b[A-Za-z][A-Za-z0-9_]*\b/g,token=>labels[token]||token)
  return text.replace(/\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b/g,'来源待核实')
}
// Keep captured sales provenance in the source records, outside the business notices.
export function inventoryNotices(notices?:string[]):string[]{
  return (notices||[]).filter(text=>!(/(?:销量|销售)/.test(text)&&/(?:演示补齐|演示数据|演示销量)/.test(text)))
}
export function timeText(value?:string|null):string{
  if(!value)return '待读取'
  const date=new Date(value)
  return Number.isNaN(date.getTime())?'时间待核实':new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(date)
}
const errorLabels:Record<string,string>={
  PROCUREMENT_FIELDS_REQUIRED:'请填写预计到货日、采购负责人、税率、运费和其他费用；费用为零时填 0。',
  PROCUREMENT_DETAILS_REQUIRED:'供应商或入库仓库尚未确认，请先在商品资料中补齐。',
  ACTION_ROLE_DENIED:'当前账号无法办理这项操作，请联系有相应业务权限的员工。',
  PROPOSAL_NOT_FOUND:'没有找到这条补货建议，请核对建议编号。',
  SOURCE_CHANGED:'商品资料已更新，请重新查询当前商品，再查看补货建议。',SOURCE_STALE:'数据已过期，请先刷新库存。',
  MANUAL_INPUT_OVERRIDE_DENIED:'该字段已有有效来源值，请刷新列表后补填缺失项。',
  MANUAL_INPUT_INVALID:'填写内容不符合要求，请核对数量、交期和箱规。',MANUAL_INPUT_REASON_REQUIRED:'请填写补录依据。',
  INVENTORY_CAPTURE_REQUIRED:'请先读取当前店铺的库存数据。',INVENTORY_WINDOW_CAPTURE_REQUIRED:'当前期间尚未采集，请刷新库存数据。',
  INVENTORY_MAPPING_CHANGED:'店铺映射已变化，请重新采集。',INVENTORY_FIXTURE_WINDOW_FIXED:'演示资料使用固定期间，请恢复默认日期。',
  ERP_TRANSPORT_UNAVAILABLE:'暂时无法连接 ERP，请稍后重试。',INVALID_REQUEST:'查询条件有误，请检查必填项和日期范围。',
  INVENTORY_ATTRIBUTION_REQUIRED:'请先确认商品所属店铺和仓库。',SOURCE_REVOKED:'来源已撤回，请重新读取。',
}
export function errorText(value:unknown):string{
  const text=(value instanceof Error?value.message:String(value)).replace(/^Error:\s*/,'')
  return errorLabels[text]||(/[\u4e00-\u9fff]/.test(text)?readable(text):'读取未完成，请检查连接或刷新后重试。')
}
