async function renderFreightQuote(){
 const epoch=state.renderEpoch,root=$('#workspace');
 const rules=(await api('/api/v1/freight-rules?limit=5000')).items;
 root.innerHTML='<section class="report-page"><h1>运费试算</h1><p>按人工维护的真实规则计算；计费数量必须明确填写。</p><form id="freight-form" class="business-filter"><label>计价规则<select name="rule_id" required><option value="">请选择</option>'+rules.map(r=>'<option value="'+r.id+'">'+esc(r.name)+' / '+esc(r.billing_unit)+' / '+esc(r.currency)+'</option>').join('')+'</select></label><label>实际件数<input name="quantity" type="number" min="0" step="1"></label><label>实际重量 kg<input name="weight_kg" type="number" min="0" step="any"></label><label>实际体积 m³<input name="volume_cbm" type="number" min="0" step="any"></label><button class="primary" '+(!rules.length?'disabled':'')+'>计算运费</button></form>'+(!rules.length?'<p>请到数据维护页录入实际计价规则。</p>':'')+'<div id="freight-result" aria-live="polite"></div></section>';
 const form=$('#freight-form'),output=$('#freight-result');
 form.onsubmit=async event=>{event.preventDefault();const button=form.querySelector('button');button.disabled=true;try{const d=await api('/api/v1/freight-quote?'+new URLSearchParams(new FormData(form)));if(epoch!==state.renderEpoch)return;output.innerHTML=simpleReportTable(['计费数量','单价','最低费用','预计运费'],[[d.billable_quantity+' '+d.billing_unit,d.currency+' '+d.unit_price,d.currency+' '+d.minimum_fee,d.currency+' '+d.freight_amount]])+'<p>依据：'+esc(d.proof)+'</p>';}catch(e){output.textContent=e.message;}finally{button.disabled=false;}};
}
async function renderLogisticsCosts(){
 const epoch=state.renderEpoch,root=$('#workspace');let offset=0;const limit=50;
 root.innerHTML='<section class="report-page"><h1>物流费用</h1><form id="logistics-filter" class="business-filter"><label>货件号<input name="reference_no"></label><label>币种<input name="currency"></label><button class="primary">查询</button></form><div id="logistics-list"></div></section>';
 const form=$('#logistics-filter'),output=$('#logistics-list');
 const load=async()=>{try{const p=new URLSearchParams(new FormData(form));p.set('offset',offset);p.set('limit',limit);const d=await api('/api/v1/logistics-costs?'+p);if(epoch!==state.renderEpoch)return;output.innerHTML=simpleReportTable(['凭证ID','货件号','日期','币种','实际金额'],d.items.map(r=>[r.id,r.reference_no,r.occurred_at,r.currency,r.amount??'未知，待补齐']))+'<p>共 '+d.total+' 条</p><button data-cost-prev '+(!offset?'disabled':'')+'>上一页</button><button data-cost-next '+(offset+limit>=d.total?'disabled':'')+'>下一页</button>';}catch(e){output.textContent=e.message;}};
 form.onsubmit=e=>{e.preventDefault();offset=0;load();};root.onclick=e=>{if(e.target.hasAttribute('data-cost-prev')){offset=Math.max(0,offset-limit);load();}if(e.target.hasAttribute('data-cost-next')){offset+=limit;load();}};await load();
}
