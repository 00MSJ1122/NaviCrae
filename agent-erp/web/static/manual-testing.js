/* Manual progress is local-only. No business write request is issued here. */
const MANUAL_PROGRESS_KEY='erp_manual_testing_v1';
const MANUAL_SCENARIOS=[
 {id:'prepare',title:'开始前：独立测试与数据保护',page:'api-docs',steps:['确认是本地模拟ERP；使用自己的QA前缀和单号，先搜索再新建。','查看接口契约与当前账号权限；禁止把真实平台资料当测试凭据。','已有演练单据可能已被同事使用；已推进或缺失时新建自己的单据，不恢复旧库。']},
 {id:'product',title:'产品全字段与嵌套明细',page:'product-management',steps:['新建自有QA SKU，维护基础资料与领星扩展资料。','增加两家供应商、两级异值报价及两套箱规，保存后关闭重开并刷新。','核对第二行、小数、0/NULL；未知字段或无效数量应报错而非提示成功。']},
 {id:'purchase',title:'采购提交、驳回、审批与下单',page:'purchase-orders',fixture:'purchase',steps:['搜索QA6B56C-PO；若待提交，核对实际供应商、仓库、采购员及明细。','提交审批→审批工作台驳回→修改重提→审批通过→确认下单。','确认供应商、数量价格锁定；备注可保存；审批历史保留；重复提交不重复生成审批。']},
 {id:'stock',title:'独立仓库存守恒：入5再出5',page:'inbounds',fixture:'inbound',steps:['确认独立演练仓初始为空、QA6B56C-IN与OUT尚未过账。','入库明细2+3、合格质检、待检0、次品0、可用5；点击确认库存过账。','查看库存+5与流水；重复确认不重复增加。再到出库页确认QA6B56C-OUT，库存与流水净增减应回0。','先出库库存不足应拒绝。不要删除流水；下一位测试员新建独立单据。']},
 {id:'partial',title:'分次收货与异常路径',page:'receiving',fixture:'partial-a',steps:['核对原采购已下单；搜索QA6B56-SD-PARTIAL-A/B（4+6）。','分别收货，核对采购累计到货4→10与关联入库单；重复收货不重复造单。','多SKU在送货明细逐行填写本次数量；核对每个SKU累计不超采购。预检逐行质检后自动仅收良品、次品留供应商；仓检先收再检，免检直接产生待入库；最后显式过账。']},
 {id:'payments',title:'采购付款与结束到货',page:'purchase-orders',capability:'purchase_settlement',steps:['先在开放接口确认本版已声明付款和结束到货动作，再使用自有采购单。','填写本地付款参考、原币种、实际金额；分次付款核对累计与资金流水，不执行真实银行支付。','重复参考不能双记账、超额及币种不匹配应拒绝；结束到货需填写原因并核对未到货量和历史。']},
 {id:'stock-more',title:'次品、调拨与冲销',page:'outbounds',capability:'stock_extensions',steps:['本版契约声明后，使用自有空仓和单据演练，不能冲销历史数据。','合格与次品分开核对；次品不得作为可用库存发出。','调拨出库核对在途、收货后目标仓增量；重复接收不重复记账。','冲销填写原因、保留原流水并生成反向流水；已有下游消耗时必须拒绝不安全冲销。']},
 {id:'sales',title:'逐SKU分批销售发货与幂等',page:'sales-orders',capability:'sales_shipments',steps:['自建两SKU销售单A2+B3和独立仓各10可用库存；未付款发货须拒绝，登记原币种全额本地收款。','收款与发货窗口填写独立批次参考号、承运商和追踪号，首批只发A1；核对部分发货、A待发1/B待发3、库存19及第一出库流水。','冻结部分发货订单应隐藏发货并由服务端阻断；解冻恢复部分发货。活动盘点期间发货或库存不足均须整笔回滚，不留下出库/发货/审计半成品。','第二批A1+B3后应已发货、库存15；逐个打开两笔出库流水，任一关联出库不可编辑删除或独立冲销。重复同参考同内容不得双扣，不同内容、超发、重复SKU、空明细必须拒绝。','旧ship仅carrier/tracking_no仍全量出库，同内容重试不写库存/审计；已有分批记录时旧ship不得隐式发送余量。历史单不重放。','RMA读取累计已发减已授权数量，首批之后只可退A1、不可退未发B；最终可退总量不超过A2+B3，退货不恢复待发量。本地凭证不代表平台收款或物流推送。']},
 {id:'fba',title:'本地FBA审批、发运与接收',page:'fba-plans',capability:'fba_workflow',steps:['新建自有FBA计划，核对商品和仓库。原QA6B56-PLAN仅参考，不把旧状态当新工作流通过。','提交审批通过后生成待发货单，显式发运并核对关联出库流水。','接收量不得超发运量，重复动作不双记；本地记录不代表Amazon确认。']},
 {id:'count',title:'盘点、业务锁与差异调整',page:'stocktaking',steps:['建立自有仓库批次后创建快照，逐批填写良品/次品实盘数，保存查看差异。','草稿期间若库存变动须重盘；提交后整仓锁定，出入库、调拨、退货入库及普通库存编辑应被拒绝且不留半成品。','审批后差异过账并核对流水；重复不重记。取消释放锁，已过账可在库存未变化时补偿冲销。存在未分类不可用量须先完成相关作业。']},
 {id:'returns',title:'销售退货入库与本地退款',page:'rma-management',steps:['从本地部分或全部已发货订单新建退货，按累计已发减已授权逐SKU填写数量及原币种授权退款额。','授权后记录逐SKU良品次品，确认退货收货产生关联入库并记库存。累计退货不可超过原发货。','登记本地退款参考，检查负财务凭证与原收款净额，重复不双记。此动作不执行银行退款，关联退货入库不可单独冲销。']},
 {id:'amendment',title:'采购变更与付款补偿',page:'purchase-amendments',steps:['选择已下单采购，填写修改原因，比较原值与拟变更明细/金额。','提交→审批→显式应用；金额不能低于净已付，逐SKU数量不能低于已收。审批中订单付款/收货变动应拒绝过期变更。','在采购付款历史选择准确付款ID/流水号，点击该行冲销，填写参考/原因；核对原正记录、补偿负凭证、冲销时间及净额。采购变更页也可搜索旧采购进入付款历史，不需猜测ID，不执行银行退款。']},
 {id:'dimensions',title:'Listing查询维度',page:'listing',steps:['选择Listing的FBA查询维度，绑定实际sid+FNSKU，填写两个属性、两个有效员工负责人。','保存刷新核对第二项，按attribute/asin_principal和合法高级条件查询验证过滤。','重复绑定、无效员工及未知高级条件应拒绝，不静默忽略。']},
 {id:'roles',title:'账号权限与错误检查',page:'login-accounts',capability:'access_control',steps:['管理员创建独立测试账号并赋最小角色；不要改变主管理员。','用另一浏览器会话登录，核对可见页面与API服务端拒绝越权（不能仅隐藏按钮）。','停用测试账号后旧会话也应失效；恢复或重置密码由管理员操作，凭据不得写入测试记录。']},
 {id:'api',title:'接口与人工结果记录',page:'api-docs',steps:['在开放接口逐个查看路径、请求字段、响应嵌套字段、错误和只读/维护边界。','只读试查核对筛选生效；写入动作在业务页执行并重新GET/刷新核对。','批量结果即使code=0仍须看成功数、失败数和逐单原因。','勾选本页已执行步骤；这只是本浏览器人工记录，不代表自动测试或全官方功能验收。']}
];
function manualProgress(){try{return JSON.parse(localStorage.getItem(MANUAL_PROGRESS_KEY)||'{}')||{};}catch(e){return {};}}
async function renderManualTesting(){
 const workspace=$('#workspace');workspace.innerHTML='<section class="manual-center"><h1>人工测试中心</h1><p role="status">正在只读检查预置单据…</p></section>';
 try{const data=await api('/api/v1/manual-testing');if(state.page!=='manual-testing')return;
  if(data.status==='NO_TEST_BUSINESS_DATA'){
    workspace.innerHTML='<section class="manual-center"><h1>自有 ERP 验收</h1><p>'+esc(data.message)+'</p><p>新建业务库没有教学演练单据。真实 Agent 客户端的采集、订单查询、审批提交与库存事务在隔离测试库验收，验收数据不写入当前业务库。</p><button data-manual-refresh>重新检查</button><button data-own-maintenance>打开数据维护</button></section>';
    workspace.querySelector('[data-manual-refresh]').onclick=renderManualTesting;
    workspace.querySelector('[data-own-maintenance]').onclick=()=>location.assign(BASE+'/manage');
    return;
  }
 const progress=manualProgress(),names={pending:'尚未推进（仍需核对前置条件）',missing:'未找到：请用自有单号新建',progressed:'已推进/封存：不可重置或重复消耗'};
 workspace.innerHTML='<section class="manual-center"><header><h1>人工测试中心</h1><p>只读检查 · '+esc(data.checked_at)+' · '+data.contract.paths+'路径 / '+data.contract.operations+'操作（不是完整官方API数量）</p><button data-manual-refresh>刷新就绪信息</button><button data-manual-reset>清空本浏览器勾选</button><span id="manual-save-status" role="status"></span></header><div class="scope-notice">'+data.limitations.map(esc).join('<br>')+'</div><h2>预置演练单据 · 实时状态</h2><p>独立仓：'+(data.warehouse?esc(data.warehouse.name)+'；总量 '+data.warehouse.quantity+' / 可用 '+data.warehouse.available+'（'+(data.warehouse.empty?'当前为空':'非空，请先核对流水')+'）':'未找到独立演练仓；请使用自建测试仓')+'</p><div class="manual-fixtures">'+data.fixtures.map(f=>'<article><b>'+esc(f.label)+'</b><code>'+esc(f.business_key)+'</code><p>'+esc(f.status||'不存在')+' · '+esc(names[f.readiness])+'</p><button data-manual-page="'+esc(f.page)+'" data-manual-query="'+esc(f.business_key)+'">查找单据</button></article>').join('')+'</div><h2>人工操作清单</h2><div class="manual-scenarios">'+MANUAL_SCENARIOS.map(s=>{const fixture=data.fixtures.find(f=>f.key===s.fixture),available=!s.capability||data.capabilities[s.capability];return '<article><h3>'+esc(s.title)+'</h3>'+(s.capability?'<p class="scope-notice">'+(available?'随版契约已声明相关动作；请核对具体操作和当前权限，不等于场景已验收。':'当前契约未声明此扩展：本场景暂不可标作功能通过，勿用普通CRUD伪造状态。')+'</p>':'')+'<ol>'+s.steps.map((text,i)=>'<li><label><input type="checkbox" data-manual-step="'+s.id+'-'+i+'" '+(progress[s.id+'-'+i]?'checked':'')+'> '+esc(text)+'</label></li>').join('')+'</ol><button data-manual-page="'+s.page+'" data-manual-query="'+esc(fixture?.business_key||'')+'">进入业务页面</button></article>';}).join('')+'</div></section>';
 workspace.querySelector('[data-manual-refresh]').onclick=renderManualTesting;
 workspace.querySelector('[data-manual-reset]').onclick=async()=>{if(!await erpConfirm('仅清空本浏览器的人工步骤勾选，不修改、删除或重置任何业务数据。是否继续？'))return;try{localStorage.removeItem(MANUAL_PROGRESS_KEY);renderManualTesting();}catch(e){toast('浏览器禁止保存进度','error');}};
 workspace.querySelectorAll('[data-manual-step]').forEach(el=>el.onchange=()=>{try{const p=manualProgress();if(el.checked)p[el.dataset.manualStep]=true;else delete p[el.dataset.manualStep];localStorage.setItem(MANUAL_PROGRESS_KEY,JSON.stringify(p));$('#manual-save-status').textContent='已保存本浏览器勾选（不代表业务验证通过）';}catch(e){$('#manual-save-status').textContent='浏览器禁止保存进度，刷新后不保留';}});
 workspace.querySelectorAll('[data-manual-page]').forEach(el=>el.onclick=()=>selectPage(el.dataset.manualPage,{query:el.dataset.manualQuery||''}));
 }catch(error){if(state.page==='manual-testing')workspace.innerHTML='<section class="manual-center"><h1>人工测试中心</h1><p role="alert">无法读取就绪信息：'+esc(error.message)+'。请确认登录和权限；未执行任何业务变更。</p><button data-retry>重试</button></section>';}
}
