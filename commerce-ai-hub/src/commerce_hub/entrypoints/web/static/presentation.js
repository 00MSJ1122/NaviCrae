(() => {
  'use strict';
  const names={
    PENDING:'等待处理',RUNNING:'处理中',SUCCEEDED:'已完成',DEGRADED:'待复核',BLOCKED:'暂不可执行',FAILED:'处理失败',UNKNOWN:'待核实',
    PAID:'已支付',UNPAID:'未支付',PARTIALLY_PAID:'部分支付',SHIPPED:'已发货',UNSHIPPED:'待发货',DELIVERED:'已送达',COMPLETED:'已完成',
    CANCELLED:'已取消',CANCELED:'已取消',PENDING_PAYMENT:'待支付',PROCESSING:'处理中',REFUNDED:'已退款',PARTIALLY_REFUNDED:'部分退款',
    NONE:'无',NO_REFUND:'未退款',NOT_REFUNDED:'未退款',NOT_SHIPPED:'待发货',PENDING_REFUND:'退款处理中',CONFIRMED:'已确认',
    APPROVED:'已批准',REJECTED:'未通过',DRAFT:'待确认',KNOWN:'已核实',ESTIMATED:'估算',MISSING:'待补充',CONFLICT:'存在冲突',
    COMPLETE:'完整',PARTIAL:'部分覆盖',AVAILABLE:'可用',UNAVAILABLE:'未接入',NEEDS_INPUT:'请补充信息',ANSWERED:'查询完成',
    NO_EVIDENCE:'资料待补充',CAPABILITY_NOT_CONNECTED:'来源尚未接入',DETERMINISTIC:'已核查来源',
    SYNTHETIC_MARKET:'演示平台',SYN_DEVICE:'演示电子产品',SYN_APPAREL:'演示服装',SYN_HIGH_RISK:'高风险演示商品',SYN_EXPIRED:'过期资料演示商品',SYN_CONFLICT:'资料冲突演示商品',SYN_INJECTION:'资料校验演示商品',SYNTHETIC:'演示资料',
    LEXICAL:'关键词检索',HYBRID:'关键词与语义联合检索',LOCAL_FILE:'公司资料',MANUAL:'人工填写',
    deliveredAt:'客户签收时间',customerItemCondition:'客户商品状态',approvedPolicy:'有效业务政策',
    order:'订单资料',orderId:'订单号',capturedAt:'采集时间',captureCompletedAt:'采集时间',item_list:'商品明细',name:'名称',category:'商品类别',country:'国家',platform:'平台',description:'产品说明',
    order_sn:'订单号',orderNumber:'订单号',payment_status:'支付状态',paymentStatus:'支付状态',fulfillment_status:'履约状态',
    fulfillmentStatus:'履约状态',refund_status:'退款状态',refundStatus:'退款状态',updated_at:'更新时间',sourceUpdatedAt:'来源更新时间',
    sku:'商品货号',productName:'产品名称',variantName:'规格名称',storeName:'店铺',storeId:'店铺',warehouseName:'仓库',warehouseId:'仓库',
    stock:'总库存',available:'可售库存',frozen:'冻结库存',reserved:'预留库存',inTransit:'在途库存',quantity:'数量',salesQty:'期间销量',
    supplierName:'供应商',unitCost:'采购单价',currency:'币种',leadDays:'采购交期',moq:'最小起订量',pack:'箱规',
    inventory:'库存',products:'商品资料',warehouses:'仓库资料',sales:'销量',arrivals:'预计到货',quality:'质检',batches:'库存批次',
    losses:'损耗',history:'历史库存',inbounds:'入库',purchaseOrders:'采购行',transportEvents:'运输节点',documents:'单证',receipts:'收货',
    qualityInspections:'质检',transfers:'调拨',orders:'订单',allocations:'订单分配',packages:'包裹',outbounds:'出库',trackingEvents:'物流轨迹',
    tickets:'工单',returns:'退货',refunds:'退款',voices:'客户反馈',cohorts:'订单批次',shippingPlans:'发货计划',shipments:'货件',
    findings:'业务异常',metrics:'业务指标',gaps:'资料缺口',suggestions:'处理建议',evidenceRefs:'来源依据',
    days:'天',day:'天',piece:'件',box:'箱',ratio:'比率',USD:'美元',CNY:'人民币',
    DEMO_A:'当前员工',DEMO_B:'当前员工',DEMO_APPROVER:'当前审批人',TENANT_SHARED:'公司公共供应',PIECE:'件',KG:'千克',CBM:'立方米',SKU:'商品货号',ETA:'预计到货时间',MOQ:'最小起订量',VOC:'客户反馈',
  };
  Object.assign(names,{"id":"记录编号","order_sn":"订单号","name":"名称","sku":"商品货号","category":"商品类别","material":"材质","model":"型号","brand":"品牌","description":"商品说明","hs_code":"海关编码","customs_name":"申报品名","origin_country":"原产地","qc_method":"质检方式","qc_standard":"质检标准","product_type":"商品类型","shipments":"货件","fbaDeliveries":"仓库交付","supplierDeliveries":"供应商送货","invoices":"商业发票","sourceId":"来源单号","sourceType":"来源类型","subjectId":"业务对象","subjectType":"对象类型","status":"状态","status_text":"状态","reason":"说明","message":"业务说明","title":"标题","text":"业务内容","value":"数值","unit":"单位","quantity":"数量","amount":"金额","cost":"成本","plannedQty":"计划数量","receivedQty":"实收数量","acceptedQty":"合格数量","rejectedQty":"拒收数量","warehouse":"仓库","store":"店铺","warehouse_code":"仓库编码","warehouse_type":"仓库类型","country":"国家","site":"站点","tracking_no":"物流单号","trackingNumber":"物流单号","carrier":"承运商","deliveryNo":"送货单号","purchaseNo":"采购单号","orderNo":"订单号","return_no":"退货单号","created_at":"创建时间","updated_at":"更新时间","occurredAt":"发生时间","eta":"预计到货","kind":"业务类型","payment":"支付状态","fulfillment":"履约状态","refund":"退款状态","returns":"退货","itemList":"商品明细","data":"业务资料","items":"业务明细","records":"业务记录","resources":"业务来源",SOURCE:'来源资料',QUERY:'查询设置',USD:'美元',CNY:'人民币',HANDBOOK:'员工手册',PROCESS:'业务流程',POLICY:'业务政策',COMPLIANCE:'合规资料',FAQ:'常见问题',USER_MAINTAINED:'公司维护资料',DAYS:'天',COUNT:'条',PAIRS:'双',NEW:'新建',OPEN:'处理中',CLOSED:'已关闭',PENDING_SHIPMENT:'待发货',IN_TRANSIT:'运输中',RECEIVED:'已接收'});
  function readable(value){
    if(value==null)return '';
    const text=String(value).replace(/\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\b/g,time);
    if(/^\s*[\[{]/.test(text))return source(text);
    return text.replace(/\b[A-Za-z][A-Za-z0-9_]*\b/g,t=>names[t]||names[t.toUpperCase()]||t)
      .replace(/\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b/g,'来源待核实');
  }
  function time(value){const d=new Date(value);return value&&!Number.isNaN(d.getTime())?new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(d):'时间待核实';}
  function inventorySource(data,context){
    const resources=data.resources||{}, lines=[];
    const stores={...(data.storeNames||{}),...(context.storeNames||{})};
    const warehouses=Object.fromEntries((resources.warehouses?.records||[]).map(row=>[row.id,row.name]));
    const matches=row=>(!context.sku||!row.sku||row.sku===context.sku)&&(!context.storeId||!row.storeId||row.storeId===context.storeId)&&(!context.warehouse||!row.warehouseId||row.warehouseId===context.warehouse);
    const fields={productName:'产品名称',variantName:'商品规格',color:'颜色',size:'尺码',stock:'总库存',available:'可售库存',reserved:'预留库存',frozen:'冻结库存',unsellable:'不可售库存',inTransit:'在途库存',soldQty:'期间销量',openDemandQty:'未完成需求',quantity:'数量',eta:'预计到货',status:'状态',remainingQty:'剩余数量',receivedAt:'收货时间',ageDays:'库龄（天）',occurredAt:'发生时间',inspectedQty:'质检数量',defectiveQty:'不良数量',blocked:'是否冻结',leadDays:'采购交期（天）',moq:'最小起订量',pack:'装箱数量',supplierName:'供应商',unitCost:'采购单价',currency:'币种',unit:'单位'};
    if(context.sku)lines.push('查询商品：'+context.sku);
    if(context.storeId)lines.push('店铺：'+(stores[context.storeId]||'当前授权店铺'));
    if(data.stockObservedAt)lines.push('库存观察时间：'+time(data.stockObservedAt));
    if(data.capturedAt)lines.push('数据采集时间：'+time(data.capturedAt));
    if(data.salesWindow)lines.push('销量统计期间：'+data.salesWindow.fromDate+' 至 '+data.salesWindow.toDate);
    for(const key of ['products','inventory','sales','arrivals','batches','losses','history','inbounds','quality']){
      const group=resources[key];if(!group)continue;
      const rows=(group.records||[]).filter(matches);
      if(!rows.length){if(group.status==='UNAVAILABLE')lines.push('\n'+names[key]+'：'+readablePlain(group.reason||'资料待补充'));continue;}
      lines.push('\n'+names[key]+'（'+rows.length+' 条）');
      for(const row of rows.slice(0,12)){
        const location=[row.warehouseId?(warehouses[row.warehouseId]||'仓库名称待维护'):'',!context.storeId&&row.storeId?(stores[row.storeId]||'当前授权店铺'):''].filter(Boolean);
        lines.push('— '+[row.sku,...location].filter(Boolean).join(' · '));
        const details=[];
        for(const [field,label] of Object.entries(fields))if(row[field]!==undefined&&row[field]!==null){
          const value=typeof row[field]==='boolean'?(row[field]?'是':'否'):/(?:At|eta)$/.test(field)?time(row[field]):readablePlain(row[field]);
          details.push(label+'：'+value);
        }
        lines.push(details.join('；'));
        if(row.reason&&!(key==='sales'&&/演示补齐/.test(String(row.reason))))lines.push('说明：'+readablePlain(row.reason));
      }
      if(rows.length>12)lines.push('还有 '+(rows.length-12)+' 条，请在库存页筛选查看。');
    }
    return lines.join('\n');
  }
  function source(value,context={}){
    if(value==null)return '暂无可用原文';
    let data=value;
    if(typeof value==='string'){try{data=JSON.parse(value);}catch{return readablePlain(value);}}
    if(data?.schemaVersion==='inventory-explorer-v1'&&data.resources)return inventorySource(data,context);
    const lines=[];
    function walk(node,depth){
      if(depth>5||lines.length>150)return;
      if(Array.isArray(node)){for(const item of node)walk(item,depth+1);return;}
      if(node&&typeof node==='object'){for(const [key,v] of Object.entries(node)){
        if(!names[key]||v===null)continue;
        if(typeof v==='object'){lines.push(names[key]+'：');walk(v,depth+1);}
        else lines.push(names[key]+'：'+(/(?:At|_at)$/.test(key)?time(v):readablePlain(v)));
      }}else if(node!=null)lines.push(readablePlain(node));
    }
    walk(data,0);
    return lines.length?lines.join('\n'):'该资料已完成来源核验，当前没有可展示的业务明细。';
  }
  function readablePlain(value){return String(value??'未知').replace(/\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})\b/g,time).replace(/\b[A-Za-z][A-Za-z0-9_]*\b/g,t=>names[t]||names[t.toUpperCase()]||t).replace(/\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b/g,'来源待核实');}
  const errors={OPERATIONS_ANALYSIS_CREATE_FAILED:'核查任务未能建立，请重试。',OPERATIONS_ANALYSIS_FAILED:'本次核查未完成，请点击“重新核查”重试。',OPERATIONS_ANALYSIS_PENDING:'核查仍在后台进行，请稍后返回此页面查看结果。',SOURCE_CHANGED:'来源已变化，请刷新后重试。',SOURCE_REVOKED:'来源已撤回，请重新查询。',INVALID_REQUEST:'请检查查询条件。',ERP_TRANSPORT_UNAVAILABLE:'暂时无法连接 ERP，请稍后重试。',CLARIFICATION_EXHAUSTED:'补充信息已失效，请将完整信息重新发送。',CLASSIFIER_RATE_LIMIT:'查询较频繁，请稍后重试。'};
  window.hubPresentation={readable,time,source,label:value=>names[value]||readable(value),error:value=>errors[value]||'查询未完成，请刷新或稍后重试。'};
})();
