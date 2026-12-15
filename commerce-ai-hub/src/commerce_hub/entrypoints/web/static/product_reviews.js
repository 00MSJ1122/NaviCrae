(() => {
  'use strict';
  const $ = id => document.getElementById(id), root = $('reviews-workbench');
  if (!root) return;
  const el = (tag, text, cls) => {const n = document.createElement(tag); if(text != null) n.textContent = text; if(cls) n.className = cls; return n;};
  const dialog = $('reviews-analysis-dialog'), results = new Map(), analysisKeys = new Map();
  let config = null, capture = null, selected = null, report = null, generation = 0, busy = false;
  let productPage = 1, productPageSize = 10, loadRequest = null;
  let snapshotInvalidated=false;
  function renderSourceStatus(){
    if(!capture)return;
    const result=capture,updated=window.hubSnapshots?.current?.completedAt||result.capturedAt;
    const notes=[result.products.filter(p=>p.spu).length+' 个 SPU',result.totalReviews+' 条评论',(result.stores||[]).length+' 家店铺','更新于 '+window.hubPresentation.time(updated)];
    if(result.coverage!=='COMPLETE')notes.push('部分评论读取未完成，请刷新重试');
    for(const code of result.warnings||[])if(warningLabels[code])notes.push(warningLabels[code]);
    $('reviews-source-status').textContent=notes.join(' · ');
  }
  const errors = {
    REVIEW_ERP_REQUIRED:'请先配置 ERP 商品评论来源。',
    REVIEW_MAPPING_REQUIRED:'当前账号尚未配置商品评论店铺，请先维护 ERP 店铺映射。',
    REVIEW_STORE_DENIED:'当前账号无权查看这个店铺。',
    REVIEW_SOURCE_SCOPE_DENIED:'ERP 返回的评论店铺不一致，请核对店铺映射后重新抓取。',
    REVIEW_CAPTURE_DENIED:'这次评论采集已无法访问，请重新抓取。',
    REVIEW_MAPPING_CHANGED:'店铺映射已变更，请重新抓取评论。',
    REVIEW_WINDOW_INVALID:'请填写有效的开始、结束日期，结束日期须晚于或等于开始日期。',
    REVIEW_PRODUCT_REQUIRED:'请先选择已确认 SPU 的商品。',
    REVIEW_SPU_REQUIRED:'请先在 ERP 补充该商品的 SPU（款式编码），再重新抓取。',
    REVIEW_REPORT_PROCESSING:'分析仍在处理中，请稍后重试；原请求不会重复调用。',
    REVIEW_REPORT_INTERRUPTED:'上次分析已中断。请重新生成分析，原请求不会自动重发。',
    REVIEW_RATE_LIMIT:'短时间分析次数较多，请稍后继续。',
    REVIEW_MODE_CHANGED:'分析来源配置已变化，请重新抓取并分析。',
    OPERATIONS_MAPPING_REQUIRED:'请先配置当前账号与 ERP 店铺的映射。',
    ACTION_ROLE_DENIED:'当前账号没有分析权限，请联系管理员。',
    ERP_SOURCE_DENIED:'ERP 暂未授权读取这些评论，请检查 ERP 账号权限。',
    ERP_TRANSPORT_UNAVAILABLE:'暂时无法连接 ERP，请稍后重新抓取。',
  };
  const warningLabels = {
    REVIEW_DATE_UNKNOWN:'部分评论缺少可核实的日期，未纳入指定期间。',
    REVIEW_DUPLICATE_CONFLICT:'存在同一来源编号内容不一致的评论，已保留首条并标记待复核。',
    REVIEW_TEXT_CLIPPED:'部分长评论仅分析了前 2400 字，请复核完整原文。',
    REVIEW_PRODUCT_METADATA_PARTIAL:'部分商品主数据未读取完整，请补充 SPU 关联。',
    REVIEW_SPU_UNMAPPED:'部分评论缺少明确 SPU，已保留为待补充，未并入其他商品。',
    REVIEW_SYNTHESIS_UNAVAILABLE:'大模型汇总未完成，当前改进清单为待验证参考建议。',
    REVIEW_SYNTHESIS_INCOMPLETE:'大模型汇总不完整，当前改进清单需人工复核。',
    REVIEW_SYNTHESIS_UNGROUNDED:'部分模型建议缺少有效原文依据，已改为参考建议。',
    REVIEW_BUDGET_EXCEEDED:'本次语义分析超出预算，当前使用规则初步归类。',
  };
  function humanError(error) {return errors[error.message] || window.hubPresentation.error(error.message);}
  function setError(error) {$('reviews-error').hidden = !error; $('reviews-error').textContent = error ? humanError(error) : '';}
  function setAnalysisError(error) {$('reviews-analysis-error').hidden = !error; $('reviews-analysis-error').textContent = error ? humanError(error) : ''; $('reviews-analysis-retry').hidden = !error;}
  function setBusy(value) {
    busy = value; $('reviews-refresh').disabled = value;
    $('reviews-table-wrap').setAttribute('aria-busy', String(value && !capture));
    $('reviews-analysis-retry').disabled = value;
    for(const button of $('reviews-products').querySelectorAll('[data-analyze-product]')) {
      const product = capture?.products.find(p => p.key === button.dataset.analyzeProduct);
      button.disabled = value || !product?.spu || !product.reviewCount;
      button.textContent = value && product?.key === selected?.key ? '分析中…' : '分析';
    }
  }
  async function request(url, body, key) {
    const session = await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'});
    if(!session.ok) {window.dispatchEvent(new Event('hub-session-invalid')); location.replace('/login'); throw new Error('SESSION_REQUIRED');}
    const auth = await session.json();
    const response = await fetch(url,{method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',
      headers:body?{'Content-Type':'application/json','X-CSRF-Token':auth.csrfToken,...(key?{'Idempotency-Key':key}:{})}:{},
      ...(body?{body:JSON.stringify(body)}:{})});
    const result = await response.json();
    if(response.status===401) {window.dispatchEvent(new Event('hub-session-invalid')); location.replace('/login');}
    if(!response.ok) throw new Error(result.error?.code||'REQUEST_FAILED');
    return result;
  }
  function clearReport() {
    report=null; $('reviews-report').hidden=true; $('reviews-brief').value=''; $('reviews-copy-status').textContent='';
    for(const id of ['summary','statistics','metrics','scope-note','coverage','report-notice','issues','positives','customer-suggestions','improvements','improvement-mode'])$('reviews-'+id).replaceChildren();
  }
  function showTableMessage(message) {
    const row=el('tr'), cell=el('td',message,'reviews-table-empty');cell.colSpan=8;row.append(cell);$('reviews-products').replaceChildren(row);
  }
  function renderProducts() {
    const q=$('reviews-product-search').value.trim().toLocaleLowerCase();
    const products=(capture?.products||[]).filter(p=>[p.name,p.spu,...(p.skus||[]),p.sku].filter(Boolean).join(' ').toLocaleLowerCase().includes(q));
    const pages=Math.max(1,Math.ceil(products.length/productPageSize));productPage=Math.min(productPage,pages);
    $('reviews-products').replaceChildren(...products.slice((productPage-1)*productPageSize,productPage*productPageSize).map(p=>{
      const row=el('tr');row.dataset.productKey=p.key;
      const spu=el('th',p.spu||'待补充','review-spu-cell');spu.scope='row';
      const name=el('td',null,'review-name-cell');name.append(el('strong',p.name));if(p.supplierName)name.append(el('small',p.supplierName));
      const stores=el('td',null,'review-store-cell');stores.append(el('span',(p.storeCount??p.stores?.length??0)+' 家店铺'));
      const storeNames=(p.stores||[]).map(s=>s.name).filter(Boolean).join('、');if(storeNames)stores.append(el('small',storeNames));
      const variants=el('td',String(p.skus?.length??p.variants?.length??(p.sku?1:0)),'review-numeric');variants.title=(p.skus||[p.sku]).filter(Boolean).join('、');
      const count=el('td',String(p.reviewCount),'review-numeric review-count-cell');
      const rating=el('td',p.averageRating==null?'—':Number(p.averageRating).toFixed(2),'review-numeric');
      const low=el('td',String(p.lowRatingCount??0),'review-numeric');if(p.lowRatingCount)low.classList.add('review-low-rating');
      const action=el('td',null,'review-row-action'),button=el('button','分析','primary');button.type='button';button.dataset.analyzeProduct=p.key;
      button.setAttribute('aria-label','分析 '+(p.spu||p.name)+' 的评论');
      if(!p.spu)button.title='请先在 ERP 补充 SPU 款式编码';
      button.addEventListener('click',()=>analyzeProduct(p));action.append(button);
      if(results.has(p.key))action.append(el('small','已分析'));
      row.append(spu,name,stores,variants,count,rating,low,action);return row;
    }));
    if(!products.length)showTableMessage(capture?.products.length?'没有匹配的 SPU，请调整搜索内容。':'当前授权店铺暂无商品评论。');
    const spuCount=(capture?.products||[]).filter(p=>p.spu).length;
    $('reviews-product-count').textContent=spuCount+' 个 SPU'+(q?' · 匹配 '+products.length+' 项':'')+((capture?.products||[]).some(p=>!p.spu)?' · 含待补充评论':'');
    window.hubPagination.controls($('reviews-product-pager'),{page:productPage,pageSize:productPageSize,total:products.length,label:'SPU 评论列表分页'},(page,size)=>{productPage=page;productPageSize=size;renderProducts();});
    setBusy(busy);
  }
  async function loadReviews(force=false) {
    if(root.hidden||loadRequest||busy||(capture&&!force))return;
    const serial=++generation;config=null;capture=null;selected=null;results.clear();analysisKeys.clear();productPage=1;
    clearReport();setError(null);setAnalysisError(null);if(dialog.open)dialog.close();setBusy(true);
    showTableMessage('正在自动读取各店铺的商品评论…');$('reviews-product-count').textContent='正在加载…';$('reviews-product-pager').replaceChildren();
    $('reviews-source-status').textContent='正在读取全部授权店铺的评论，并按 SPU 汇总…';
    const pending=(async()=>{
      const value=await request('/api/v1/product-reviews/config');if(serial!==generation)return;
      config=value;
      if(!config.stores.length)throw new Error(config.unavailable||'REVIEW_MAPPING_REQUIRED');
      let result=force?null:await request('/api/v1/product-reviews/snapshot');
      if(!result||result.captureRequired)result=await request('/api/v1/product-reviews/captures',{storeIds:config.stores.map(s=>s.id),dateFrom:null,dateTo:null});
      if(serial!==generation)return;
      capture=result;renderProducts();
      renderSourceStatus();
    })();loadRequest=pending;
    try {await pending;}
    catch(error) {if(serial===generation){setError(error);showTableMessage('评论列表读取未完成，请点击“刷新列表”重试。');$('reviews-product-count').textContent='加载未完成';$('reviews-source-status').textContent='请检查来源连接后刷新列表。';}}
    finally {if(serial===generation){loadRequest=null;setBusy(false);if(snapshotInvalidated){snapshotInvalidated=false;capture=null;loadReviews();}}}
  }
  function showProduct(product) {
    $('reviews-product-name').textContent=(product.spu?'SPU '+product.spu+' · ':'')+product.name;
    $('reviews-product-meta').textContent=[(product.storeCount||product.stores?.length||0)+' 家店铺',(product.skus?.length||(product.sku?1:0))+' 个 SKU',product.reviewCount+' 条评论',product.supplierName?'供应商 '+product.supplierName:null].filter(Boolean).join(' · ');
    if(!dialog.open)dialog.showModal();
    dialog.querySelector('.reviews-dialog-body').scrollTop=0;$('reviews-dialog-close').focus({preventScroll:true});
  }
  async function analyzeProduct(product, retry=false) {
    if(busy||!capture||!product.spu||!product.reviewCount||!capture.products.some(p=>p.key===product.key))return;
    selected=product;clearReport();setAnalysisError(null);showProduct(product);
    if(results.has(product.key)&&!retry){renderReport(results.get(product.key));$('reviews-analysis-status').textContent='已打开本次评论的分析结果。';return;}
    const serial=generation;setBusy(true);$('reviews-analysis-progress').hidden=false;
    $('reviews-analysis-status').textContent='正在按 SPU 分析各店铺的评论，完成后将在此显示问题总结、顾客建议与改进清单。';
    const key=analysisKeys.get(product.key)||crypto.randomUUID();analysisKeys.set(product.key,key);
    try {
      const value=await request('/api/v1/product-reviews/analyses',{captureId:capture.captureId,productKey:product.key},key);
      if(serial!==generation)return;
      results.set(product.key,value);analysisKeys.delete(product.key);renderReport(value);renderProducts();
      $('reviews-analysis-status').textContent='分析已保存，可查看评论依据或复制沟通稿。';
    } catch(error) {
      if(serial===generation){if(error.message==='REVIEW_REPORT_INTERRUPTED')analysisKeys.delete(product.key);setAnalysisError(error);$('reviews-analysis-status').textContent='本次分析尚未完成，请稍后重试。';}
    } finally {if(serial===generation){$('reviews-analysis-progress').hidden=true;setBusy(false);if(snapshotInvalidated){snapshotInvalidated=false;capture=null;loadReviews();}}}
  }
  function renderReport(value) {
    report=value;$('reviews-report').hidden=false;
    const verified=value.verification==='MODEL_GROUNDED';
    $('reviews-verification').textContent=verified?(value.synthesisVerification==='MODEL_GROUNDED'?'大模型 SPU 总结 · 引文已核验':'历史语义归类 · 引文已核验'):value.verification==='REPLAY'?'演示回放 · 待人工复核':value.verification==='MODEL_CLASSIFIED'?'语义归类完成 · 汇总待复核':'规则初步归类 · 待人工复核';
    $('reviews-verification').classList.toggle('caution',!verified);
    $('reviews-summary').textContent=value.summary;
    $('reviews-statistics').textContent=value.statisticsSummary||'';
    $('reviews-coverage').replaceChildren(...(value.storeBreakdown||[]).map(s=>el('p',s.storeName+'：采集 '+s.availableReviewCount+' 条 / 分析 '+s.analyzedReviewCount+' 条')));
    if(value.variantBreakdown?.length)$('reviews-coverage').append(el('p','规格覆盖：'+value.variantBreakdown.map(v=>(v.sku||'未知 SKU')+' '+v.analyzedReviewCount+'/'+v.availableReviewCount+' 条').join('；')));
    $('reviews-metrics').replaceChildren(...[[value.reviewCount,'本次分析评论'],[value.averageRating??'—','平均星级'],[value.negativeReviewCount,'正文提及问题'],[value.lowRatingCount,'1–2 星评价']].map(([v,label])=>{const n=el('div',null,'review-metric');n.append(el('strong',String(v)),el('span',label));return n;}));
    $('reviews-scope-note').textContent=value.countingNote;
    const notes=[];
    if(value.sampled)notes.push('当前分析 '+value.reviewCount+'/'+value.availableReviewCount+' 条评论，按店铺与 SKU 分层选取最新评论；其余评论尚未进入本报告。');
    if(value.coverage!=='COMPLETE')notes.push('来源采集未完整覆盖，统计仅适用于已采集样本。');
    if(value.datasetKind==='SYNTHETIC_TEACHING')notes.push('来源为教学 ERP 演示数据。');
    if(!verified)notes.push('大模型分析未完整完成，改进清单含参考建议，请人工复核。');
    if(!value.product.spu)notes.push('这是此前按单店商品生成的历史报告；请重新采集生成跨店 SPU 分析。');
    if(value.unclassifiedCount)notes.push(value.unclassifiedCount+' 条评论尚未归类。');
    for(const code of value.warnings||[])if(warningLabels[code])notes.push(warningLabels[code]);
    $('reviews-report-notice').hidden=!notes.length;$('reviews-report-notice').textContent=notes.join(' ');
    $('reviews-issues').replaceChildren(...value.issues.map(issue=>{
      const card=el('article',null,'review-issue'),heading=el('div',null,'review-issue-heading');
      heading.append(el('h3',issue.label),el('span',issue.count+' 条 · '+(issue.share*100).toFixed(1)+'% · '+issue.priority));
      card.append(heading);
      const finding=(value.findings||[]).find(f=>f.category===issue.category);
      if(finding)card.append(el('p',finding.finding));
      card.append(evidenceDetails(issue.evidence));return card;
    }));
    if(!value.issues.length)$('reviews-issues').textContent='当前未识别明确问题，请结合原文复核；评论不足时暂不推断商品缺陷。';
    $('reviews-positives').replaceChildren(...value.positives.map(p=>el('p',p.label+' · '+p.count+' 条认可')));
    if(!value.positives.length)$('reviews-positives').textContent='当前没有归类到的明确优点。';
    $('reviews-customer-suggestions').replaceChildren(...(value.customerSuggestions||[]).map(s=>{const card=el('article',null,'review-issue');card.append(el('h3',s.suggestion),evidenceDetails(s.evidence));return card;}));
    if(!value.customerSuggestions?.length)$('reviews-customer-suggestions').textContent='本次未提取到明确的顾客改进建议。';
    $('reviews-improvement-mode').textContent=value.synthesisVerification==='MODEL_GROUNDED'?'大模型生成 · 待沟通验证':'参考建议 · 需人工复核';
    const improvements=value.improvements||(value.issues||[]).map(i=>({priority:'P2',action:i.suggestion,owner:i.owner,validation:i.verification,evidence:i.evidence}));
    $('reviews-improvements').replaceChildren(...improvements.map((item,i)=>{const card=el('article',null,'review-issue');card.append(el('h3',(i+1)+'. '+item.priority+' · '+item.action),el('p','建议对接：'+item.owner),el('p','验证方法：'+item.validation),evidenceDetails(item.evidence));return card;}));
    if(!improvements.length)$('reviews-improvements').textContent='当前没有充分依据生成改进项目，请结合评论原文复核。';
    $('reviews-brief').value=value.supplierBrief;
  }
  function evidenceDetails(entries) {
    const details=el('details');details.append(el('summary','查看 '+entries.length+' 条评论依据'));
    for(const e of entries){const quote=el('blockquote',e.quote);const source=report?.reviews.find(r=>r.id===e.reviewId);quote.append(el('small',[source?.storeName||e.storeName,source?.sku||e.sku,'评论 '+(source?.sourceReviewId||e.reviewId),source?.rating==null?'':source.rating+' 星'].filter(Boolean).join(' · ')));details.append(quote);}return details;
  }
  $('reviews-refresh').addEventListener('click',()=>loadReviews(true));
  $('reviews-product-search').addEventListener('input',()=>{productPage=1;if(capture)renderProducts();});
  $('reviews-dialog-close').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('close',()=>{if(!root.hidden){const button=[...$('reviews-products').querySelectorAll('[data-analyze-product]')].find(n=>n.dataset.analyzeProduct===selected?.key);button?.focus({preventScroll:true});}});
  $('reviews-analysis-retry').addEventListener('click',()=>{if(selected)analyzeProduct(selected,true);});
  $('reviews-copy').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('reviews-brief').value);$('reviews-copy-status').textContent='已复制沟通稿，可补充后发给对应负责人。';}catch{$('reviews-brief').focus();$('reviews-brief').select();$('reviews-copy-status').textContent='请按 Ctrl+C 复制选中的沟通稿。';}});
  $('reviews-download').addEventListener('click',()=>{if(!report)return;const url=URL.createObjectURL(new Blob([$ ('reviews-brief').value],{type:'text/plain;charset=utf-8'})),a=el('a');a.href=url;a.download='商品评论改进建议-'+String(report.product.spu||report.product.sku||'商品').replace(/[<>:"/\\|?*]/g,'_')+'.txt';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
  window.addEventListener('hub-route-change',()=>{if(root.hidden){if(dialog.open)dialog.close();}else loadReviews();});
  window.addEventListener('hub-snapshot-status',renderSourceStatus);
  window.addEventListener('hub-snapshots-refreshed',()=>{if(busy){snapshotInvalidated=true;return;}capture=null;loadReviews();});
  window.addEventListener('hub-session-invalid',()=>{
    generation++;loadRequest=null;config=null;capture=null;selected=null;results.clear();analysisKeys.clear();clearReport();setError(null);setAnalysisError(null);
    $('reviews-analysis-progress').hidden=true;if(dialog.open)dialog.close();
    $('reviews-product-name').textContent='商品分析';$('reviews-product-meta').textContent='';$('reviews-analysis-status').textContent='';$('reviews-product-search').value='';
    showTableMessage('请登录后查看商品评论。');$('reviews-product-pager').replaceChildren();$('reviews-product-count').textContent='';$('reviews-source-status').textContent='';setBusy(false);
  });
  loadReviews();
})();
