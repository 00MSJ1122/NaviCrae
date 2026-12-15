# 核心业务、Agent 运行与接口设计

从现有开发交接材料整合当前主线的业务流程、数据对象、API、预算恢复与故障处理。精确合同和行为以对应源码、迁移及配置为准。部署与测试步骤见[开发指南](development.md)。

## 1. 补货、采购与仓储执行业务交接

### 1.1 目标、角色和输入输出

目标是将“库存是否充足”的判断转成可解释、可审批、可追踪的采购或仓储业务动作。

| 项目 | 交接内容 |
|---|---|
| 参与人 | 运营、采购、仓库、审批人、ERP 维护人员 |
| 输入 | 授权店仓、明确 SKU、销售窗口、可用库存、已核实在途/供应、交期、安全天数、MOQ、装箱数、供应商及必要报价资料 |
| 输出 | 冻结快照、规则结果、证据、补货报告、建议版本、审批记录、ERP 执行和回查记录 |
| 权威结果 | ERP 中的业务单据、审批状态和实际库存账 |
| 核心入口 | 补货工作台、库存查询、仓储物流表单 |

### 1.2 补货到 ERP 的流程

```mermaid
flowchart TD
  S["选择授权店仓、SKU 和窗口"] --> C["获取 ERP 数据并冻结快照"]
  C --> Q{"数据和映射完整？"}
  Q -- 否 --> M["补录并复核来源"]
  M --> C
  Q -- 是 --> R["程序测算数量、缺项与证据"]
  R --> A["领域解释与 A08 审校"]
  A --> P["生成可编辑建议版本"]
  P --> H["业务审批"]
  H --> F{"执行前：权限、版本、数据、供应商仍有效？"}
  F -- 否 --> P
  F -- 是 --> E["按同一执行键提交 ERP"]
  E --> O{"外部结果"}
  O -- 确认成功 --> V["回查 ERP 单据和目标状态"]
  O -- 确认拒绝 --> X["记录失败原因，修正后重新审批"]
  O -- 超时或断连 --> N["保留 UNKNOWN，不盲目重发"]
  N --> K["按原执行键只读核对"]
  K --> V
  K --> N
  V --> D["展示单据号、实际状态和后续业务节点"]
```

### 1.3 数量规则和数据口径

当前补货规则版本为 `repl-2.0-whole-piece`。交接时应同时保留规则版本和输入快照，不能仅保存一条最终数量。

```text
目标库存 = ceil(日均需求 × (交期天数 + 安全天数))
净缺口 = max(目标库存 - 可用库存 - 已核实可计入供应, 0)

净缺口 = 0 时：建议补货量 = 0
净缺口 > 0 时：
建议补货量 = ceil(max(净缺口, MOQ) / 装箱数) × 装箱数
```

规则使用时必须满足：

- 交期、安全天数、MOQ、装箱数都有明确来源和有效值，不能让模型猜测。
- 安全天数是业务参数，不能描述为已训练的需求预测模型。
- 已提供“可用库存”时，不重复扣减预占量；必须核对来源字段定义。
- 未知值保留为空或缺项，不能自动变成 0。
- 金额和数量按合同使用 Decimal/规定精度，展示四舍五入不能改变执行值。
- 日序列需求使用累计量取整后的差额，避免低销量每天向上取整造成累计虚增。
- 业务窗口、源时区、店铺映射和去重范围随快照一起记录。

### 1.4 建议审批与执行前复核

建议必须绑定具体分析、SKU 范围、数量、供应商、版本和目标 ERP。审批后的关键字段变动应生成新版本并重新审批。

执行前至少检查：

1. 当前用户仍具备目标店仓和动作权限。
2. 建议版本、审批版本和执行内容一致。
3. ERP 商品、店铺、供应商映射仍有效。
4. 来源事实没有发生影响业务结论的变化。
5. 写开关、目标系统和动作类型允许。
6. 同一业务动作没有已经成功或结果未知的执行记录。

工作空间刷新时间改变，不应单独导致有效审批失效；有意义的业务数据版本变化需要重新复核。最终以执行前复核代码及回执为准。

### 1.5 仓储物流表单

现有 14 类表单覆盖：签收入库、出库申请、调拨、发货计划、质检、供应商到货、出库确认、调拨接收、盘点、库存调整、物流更新、物流费用、仓库创建及更新。

业务流程为：上传/录入 → 提取字段 → 人工修正 → 校验引用和必填项 → 审批 → 执行 → ERP 回查。

| 动作 | 交接时要确认的业务效果 |
|---|---|
| 创建入库相关单据 | 是否仅建单，何时完成实际入库与过账 |
| 出库申请 | 申请状态及后续仓库执行责任 |
| 出库确认 | 是否已扣减正确仓库和 SKU 库存 |
| 调拨 | 来源出库、运输中和目的仓接收分别确认 |
| 调拨接收 | 是否增加目的仓，数量与原调拨一致 |
| 盘点 | 盘点录入、审批与差异过账分别确认 |
| 库存调整 | 原因、批准人、调整前后数量及账务影响 |
| 发货计划 | 审批成功不能表示实物已经发运 |
| 物流费用 | 登记费用不表示实际支付完成 |

OCR 和模型提取只负责生成候选字段，不能替代原始单据。扫描件识别失败应保留原文件、错误和人工修订记录。

### 1.6 状态、异常与验收

业务建议、审批、执行账本和 ERP 目标状态分别记录，不通过一列“完成”概括全部过程。

| 异常 | 处理 |
|---|---|
| 缺销售、库存、交期或供应商映射 | 返回缺项并进入补录/复核，不直接执行 |
| 审批后关键内容变化 | 生成新版本，重新审批 |
| API 返回成功但缺业务单号 | 继续回查，不认定业务完成 |
| ERP 超时或网络中断 | 执行结果保留 UNKNOWN；使用原执行键核对 |
| 批量部分成功 | 保留每项结果，只处理可确认未成功的项 |
| 当前授权撤销 | 停止新动作；保留历史审计 |
| 刷新后显示旧数据 | 检查快照版本、刷新任务及业务版本，不直接重建采购单 |

验收至少包含：完整与缺项输入、0 缺口、MOQ/装箱取整、低日销量、权限越界、审批失效、重复请求、ERP 拒绝、提交超时及回查恢复。须核对 ERP 的真实业务效果，不能仅截取 Hub 成功提示。

实现入口：[补货协作](../commerce-ai-hub/src/commerce_hub/modules/collaboration/application/replenishment.py)、[补货执行](../commerce-ai-hub/src/commerce_hub/modules/execution/application/replenishment.py)、[提交前复核](../commerce-ai-hub/src/commerce_hub/modules/integrations/replenishment_preflight.py)、[业务表单执行](../commerce-ai-hub/src/commerce_hub/modules/execution/application/business_forms.py)。

---


## 2. 客服、知识、评论、运营与经营分析交接

### 2.1 客服与公司知识库

**目标与角色**：客服及内部员工依据已批准、生效且适用的政策回答问题；知识维护人员负责导入、发布、撤销和冲突处理。

**输入输出**：输入为问题、授权范围、平台/国家/类目及相关业务事实；输出为答案、依据文档与片段、版本、适用条件、缺项和需人工确认事项。

**业务流程**：

1. 验证用户和读取范围。
2. 确认问题的场景及必要上下文。
3. 从已批准且生效的知识版本中检索候选片段。
4. 按平台、国家、类目、有效期等筛选适用材料。
5. 生成有引用的答复并执行相应校验或审校。
6. 保留请求、证据和模型调用记录；无法确定时提示补充事实或人工处理。

**实现与维护**：

- 默认 `LEXICAL` 检索；`HYBRID` 为可选模式，组合词法/BM25、Embedding 和 Milvus。
- 默认 Embedding 模型名为 `bge-m3:latest`，维度 1024；上线以实际索引与模型一致性为准。
- 当前检索服务 URL 校验要求带明确端口的本机 loopback HTTP 地址；迁移为远程服务需要核对代码及网络方案，不能只改环境变量。
- 知识文档、分块、索引代次和当前生效集合必须一致。服务在线不能证明索引完整或引用正确。
- 已撤销、过期、不适用或存在未解冲突的政策，不应作为确定结论的依据。
- 客服回复中的补发、退款、赔付承诺，应落到对应业务授权；生成答复不等于已执行动作。

**状态与异常**：区分原文版本、索引代次、生效状态和检索结果。材料缺失、版本冲突、索引未完成时返回可解释的缺口，不能借助模型常识补造公司政策。

**验收**：有效/过期政策、不同国家和类目、冲突材料、无答案、撤销后检索、引用定位、权限隔离、混合检索降级均需覆盖。

实现入口：[知识 API](../commerce-ai-hub/src/commerce_hub/entrypoints/api/knowledge.py)、[知识检索](../commerce-ai-hub/src/commerce_hub/modules/intelligence/retrieval/company)、[知识模型](../commerce-ai-hub/src/commerce_hub/infrastructure/knowledge_models.py)。

### 2.2 商品评论与 VOC

**目标与角色**：商品运营、客服和供应链人员将评论中的问题转成可追溯的商品改进、客服解释或 Listing 优化建议。

**输入输出**：输入为授权来源、明确 SPU/SKU/规格映射、评论原文、时间和来源标识；输出为主题、问题分类、样本统计、原文引用和建议。

**流程与实现**：

1. 获取评论快照，使用主数据中的 `products.style` 等明确 SPU 归属，不能仅根据 SKU 前缀推断。
2. 对近期评论做分层选取；当前每个 SPU 最多 240 条。
3. 模型负责分类、提取和归纳；程序负责统计及引用校验。
4. 将建议关联到具体商品、规格和原始评论。
5. 由商品/供应链人员判定应该改产品、改说明还是补充客服知识。

**状态与例外**：评论管道有自身的调用和验证记录，不能认定每份评论报告都自动通过共享 A08。评论样本是受窗口和来源限制的样本，不是总体随机抽样；样本问题占比不能直接称为真实产品缺陷率。

**验收**：错 SPU、跨颜色/尺码混淆、引用不存在、重复评论、无效来源、样本覆盖不足、规格局部问题推广到全款等情况必须检查。评论中的用户主张不能自动升级成商品材质、认证或功效事实。

实现入口：[评论应用服务](../commerce-ai-hub/src/commerce_hub/modules/analysis/application/product_reviews.py)、[评论来源](../commerce-ai-hub/src/commerce_hub/modules/integrations/product_reviews.py)、[评论数据模型](../commerce-ai-hub/src/commerce_hub/infrastructure/product_review_models.py)。

### 2.3 供给与履约运营

**目标与角色**：运营、采购、仓库和客服基于明确异常跟进业务问题。

**输入输出**：输入为库存、采购、订单、物流、退货等来源快照；输出为规则异常、解释、证据、负责人和处理记录。

**流程**：采集并冻结来源 → 领域规则检测 → 需要时生成解释/审校 → 人工认领和处理 → 对照后续事实复查。

**交接重点**：人工标记“已处理”只是协作记录。需要后续业务事实证明问题已解决时，必须核对新快照或外部凭证。设计中的持续催交、自动通知、RMA/退款工具和跨域自动结案，应逐项核验后再开放。

**异常与验收**：同一问题跨快照是否重复、数据延迟、缺字段、人工状态与真实结果不一致、责任人权限变化，均要保留原证据和处理历史。

实现入口：[运营 API](../commerce-ai-hub/src/commerce_hub/entrypoints/api/routers/operations.py)、[运营来源](../commerce-ai-hub/src/commerce_hub/modules/integrations/operations.py)、[协作应用目录](../commerce-ai-hub/src/commerce_hub/modules/collaboration/application)。

### 2.4 财务、利润与广告经营

**目标与角色**：财务和运营人员使用有口径的固定报告，必要时使用受控 AI 诊断。

| 内容 | 固定报表 | AI 诊断 |
|---|---|---|
| 财务 | FIN_REPORT | CONTRIBUTION_DIAGNOSIS |
| 广告 | ADS_FUNNEL_REPORT | FUNNEL_CHANGE |
| 计算 | 领域程序计算 | 复用领域事实后生成解释 |
| 模型/A08 | 固定报表不需要 | 按诊断链路执行 |
| 当前开放边界 | 按来源质量和权限验收 | `PERFORMANCE_DIAGNOSTICS_ENABLED` 默认 false |

**输入输出**：按店铺、商品、窗口获取费用、收入或广告事实，输出指标、来源覆盖、缺失口径、成熟度及可解释结果。金额必须携带币种，广告数据必须区分归因窗口、归因模型和回补成熟度。

**流程**：确认窗口及授权 → 采集冻结 → 检查字段覆盖与口径 → 程序计算 → 固定报表或受控诊断 → 导出/回看历史。

**关键限制**：

- 当前财务管理贡献口径不自动等于法定财务报表或完整净利润。
- 来源合同有字段，不证明真实源系统已提供完整数据。广告字段覆盖及成熟证明仍需核验。
- 当前已核对的广告行有曝光、点击、归因订单、消耗和归因销售等信息，但没有可据此确认的搜索词/关键词明细闭环。
- 本模块的分析结果不自动修改广告预算、出价、商品价格或第三方 Listing。
- 使用固定报表时 `aiVerified=false` 可以是正确结果，不能为此补跑模型。

**异常与验收**：缺费用、币种混算、分母为 0、部分覆盖、归因未成熟、跨时区窗口、同口径期间对比和重复采集，必须具有可见解释。未经字段证据和对照设计，不能把业绩变化直接归因于 Listing 优化。

实现入口：[财务 API](../commerce-ai-hub/src/commerce_hub/entrypoints/api/routers/finance.py)、[广告 API](../commerce-ai-hub/src/commerce_hub/entrypoints/api/routers/advertising.py)、[共用经营 API](../commerce-ai-hub/src/commerce_hub/entrypoints/api/routers/performance_api.py)、[广告字段与指标实现](../commerce-ai-hub/src/commerce_hub/modules/domain/metrics/advertising.py)。

---


## 3. 共享 Agent 运行、审校、预算与任务恢复

### 3.1 一次分析的执行链

请求校验 → 授权范围解析 → 场景/意图校验 → 冻结来源快照 → 领域计算 → 创建任务 → Worker 领取 → 领域候选 → A08 审校 → 唯一结果提交。

固定财务/广告报表等确定性请求按自身路径执行，不强制产生模型和审校任务。评论分析有独立管道，应按对应代码确认。

### 3.2 幂等与上下文冻结

创建分析需要幂等键。同键、同请求不创建第二条分析，当前服务以已有 ID 冲突结果（如 `ANALYSIS_ALREADY_EXISTS`）提示调用方复用；同键、不同请求返回冲突。调用方不能通过自动换键绕过重复保护。

分析需绑定：

- 请求摘要、快照 ID 和来源版本。
- 用户、租户/环境、授权范围摘要和权限代次。
- 场景、能力发布版本、模型运行模式。
- 计划版本、任务节点、尝试号、租约和截止时间。

历史结果不应在查看时悄悄换成新来源或新模型生成。

### 3.3 任务状态与结果语义

运行器中的分析终态集合为 `SUCCEEDED`、`BLOCKED`、`DEGRADED`、`FAILED`。具体业务原因以结果合同和 stop reason 为准。

| 状态/标记 | 交接判读 |
|---|---|
| READY / PENDING | 任务可领取或等待前置条件，检查 Worker 与依赖 |
| RUNNING | 检查租约、心跳、尝试号、截止时间和调用账本 |
| SUCCEEDED | 已完成该分析合同，不自动代表业务动作已执行 |
| BLOCKED | 存在阻断条件，应先查看缺项、规则或权限原因 |
| DEGRADED | 当前结果能力受限，需要按结果说明使用 |
| FAILED | 查看明确失败原因；不等同外部动作未执行 |
| aiVerified | 需成功、真实模型模式且审校通过；确定性固定报告可为 false |

A08 绑定 `candidateDigest`、`domainHash`、`reportRevision`。候选变化不能继续使用旧审校结论。

### 3.4 租约、检查点和恢复

```mermaid
flowchart TD
  C["创建分析并冻结范围、快照、发布版本"] --> R["领域任务 READY；审校任务等待"]
  R --> L["Worker 领取：尝试号、租约 token、截止时间"]
  L --> K["按节点执行并保存检查点/调用账本"]
  K --> J{"执行发生中断？"}
  J -- 否 --> F{"当前 fence 仍有效？"}
  J -- 是 --> T["等待租约过期，由运行器评估恢复"]
  T --> B{"权限、版本、预算、截止与次数允许？"}
  B -- 是 --> L
  B -- 否 --> X["受控终止并保留原因"]
  F -- 否 --> O["拒绝旧 Worker 写回"]
  F -- 是 --> D["提交领域候选"]
  D --> A["审校绑定候选摘要与版本"]
  A --> Z["提交唯一报告结果"]
  Z --> H["业务审批和外部执行走独立链路"]
```

fence 校验涵盖分析/任务身份、范围、发布版本、计划版本、尝试号、租约 token 和时间。旧 Worker 即使稍后返回，也不能覆盖已被新尝试接管的结果。

当前代码有有限租约重领、截止及尝试限制，不能当成无限重试系统。接手时应由运行器恢复，禁止直接改数据库为 READY 或清掉执行账本来“解卡”。

### 3.5 预算与模型调用

- 模型配置必须明确上下文容量、最大输出、输入/输出价格、币种及价格来源。
- 调用前按最坏预算预留，计入后续必要步骤的预算；预算不足应提前阻断。
- 请求和调用账本用于检查已发起、已完成、未知或受限的调用，不通过重建分析隐藏成本。
- `replay` 用于回放/测试；`real-model` 代表真实模型模式，但不自动代表质量已验收。
- 模型预检成功只证明连接和协议等预检项目，不等于业务内容正确。
- 模型未知回执和业务外部写 UNKNOWN 分属不同账本，排查时分别确认。

相关实现：[task_executor.py](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime/task_executor.py)、[runtime_store.py](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime/runtime_store.py)、[checkpointer.py](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime/checkpointer.py)、[call_ledger.py](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime/call_ledger.py)、[budget.py](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime/budget.py)。

---


## 4. 数据模型与接口交接

### 4.1 已有持久化对象

表名和字段以模型及迁移为准；以下是源码导航摘要，不是数据库当前行数或线上结构证明。

| 分组 | 已有对象/表 |
|---|---|
| 身份 | actor、auth_session |
| 事实与知识 | fact_record、knowledge_document |
| 分析与任务 | analysis_snapshot、analysis_run、agent_task |
| 证据与审计 | evidence_item、audit_event |
| 图执行 | graph_checkpoint、graph_write |
| 补货 | replenishment_proposal、replenishment_execution |
| 工作空间 | workspace_refresh |
| 内部助手 | assistant_requests、assistant_model_calls、assistant_document_calls |
| 仓储物流表单 | business_form、business_form_event、business_form_execution、business_form_claim |
| 内部文档 | internal_document_versions、internal_document_sections |
| 公司知识 | company_knowledge_chunks、company_knowledge_generations、company_knowledge_members、company_knowledge_active |
| 商品评论 | product_review_reports、product_review_calls |

主模型：[mysql.py](../commerce-ai-hub/src/commerce_hub/infrastructure/mysql.py)。其他模型见 [infrastructure](../commerce-ai-hub/src/commerce_hub/infrastructure)。

当前迁移为 `0001`—`0013`，分别涵盖基础分析、LangGraph、补货执行、助手、文档、知识、表单、评论、工作空间和经营角色等扩展。未发现 Listing 专用迁移。

### 4.2 主要 API 清单

基址按本地组合启动配置为 `http://127.0.0.1:8015`。以下请求仍受登录、权限、Origin、合同和业务门禁控制，不是匿名调用示例。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /health/live | 进程存活 |
| GET | /health/ready | 数据库及私有制品探针 |
| GET | /health/capabilities | 配置能力摘要 |
| POST | /analyses | 创建通用分析 |
| GET | /analyses/{analysis_id} | 分析状态 |
| GET | /analyses/{analysis_id}/result | 分析结果 |
| GET | /api/v1/replenishment/skus | 补货可用 SKU |
| GET | /api/v1/replenishment/health | 补货来源/能力相关状态 |
| GET | /api/v1/replenishment/overview | 补货概览 |
| GET | /api/v1/replenishment/scan/config | 扫描配置 |
| POST | /api/v1/replenishment/scan | 补货扫描 |
| POST | /api/v1/replenishment/analyses | 创建补货分析 |
| GET | /api/v1/replenishment/analyses/{aid} | 补货分析状态 |
| GET | /api/v1/replenishment/analyses/{aid}/report | 补货报告 |
| POST | /api/v1/replenishment/analyses/{aid}/followups | 补货追问 |
| POST | /api/v1/replenishment/analyses/{aid}/inputs | 补录分析输入 |
| POST | /api/v1/replenishment/analyses/{aid}/proposals | 创建建议 |
| GET | /api/v1/replenishment/proposals/{pid} | 查看建议 |
| POST | /api/v1/replenishment/proposals/{pid}/approve | 审批建议 |
| POST | /api/v1/replenishment/proposals/{pid}/execute | 执行已批建议 |
| POST | /api/v1/replenishment/proposals/{pid}/reconcile | 核对原执行结果 |

其他路由族：

| 前缀 | 已核对入口 | 说明 |
|---|---|---|
| /api/v1/replenishment/inventory | GET config、snapshots/{version}；POST capture、query、completion-center、attributions、completions | 查询、补录和归因 |
| /api/v1/workspace | GET snapshots、overview；POST snapshots/refresh | 工作空间快照及刷新 |
| /api/v1/business-forms | POST extract；PUT {id}；POST {id}/reextract、approve、reject、execute、reconcile | 表单提取、审批和执行；其他查询见源码 |
| /api/v1/product-reviews | GET config、snapshot、captures/{capture_id}、analyses、analyses/{report_id}；POST captures、analyses | 评论采集与报告读取 |
| /api/v1/finance | POST captures、analyses；GET analyses、analyses/{aid}、analyses/{aid}/result、analyses/{aid}/export | 财务报告与诊断 |
| /api/v1/advertising | POST captures、analyses；GET analyses、analyses/{aid}、analyses/{aid}/result、analyses/{aid}/export | 广告报告与诊断 |
| /api/v1/performance | GET source-status；POST window-query | 经营来源和窗口查询 |

API 的精确请求/响应以 [contracts](../commerce-ai-hub/src/commerce_hub/contracts) 与 [路由源码](../commerce-ai-hub/src/commerce_hub/entrypoints/api/routers) 为准。应用关闭了默认 docs/redoc 页面，接手时不能假定 `/docs` 可用。


### 4.3 数据与接口共同约束

- 查询历史结果也要验证当前访问权限。
- 每次变更保留操作者、范围、业务对象、版本和审计标识。
- 幂等冲突、缺项、来源不足、超时、明确失败应区分展示。
- 单据 ID、分析 ID、任务 ID、执行 ID 和平台请求 ID 不能混用。
- 数据源字段为空时，保留未知及覆盖信息，不能为使报表好看补 0。
- 报表导出必须保持与页面相同的授权范围、窗口、币种和数据版本。
- 私有报告和原始文件通过受控访问提供，不能直接置于静态目录。

---


## 5. 常见故障、诊断顺序与恢复

统一顺序：**确认环境和时间 → 找到业务/分析/执行 ID → 保留错误及版本 → 检查依赖 → 判断动作是否可能已发生 → 再选择恢复方式**。

| 现象 | 优先检查 | 恢复和确认 |
|---|---|---|
| start.cmd 失败 | Docker Desktop、两个容器是否存在、共享 Python 环境 | 修复明确依赖后再启动；缺容器按第 9.4 节创建 |
| PORT_8015/8020_ALREADY_IN_USE | 当前进程及上次启动元数据 | 核对是否已有正确实例；定向处理残留进程 |
| live 成功、ready 503 | 主工程 DSN、MySQL、私有目录权限/空间 | 修复后重试 ready，再做业务读取 |
| 页面登录后请求被拒 | Origin、Cookie、会话和权限代次 | 配置与访问地址一致，重新登录并复核范围 |
| 分析长期 PENDING/READY | Worker、队列、日志、模式 | 恢复正确 Worker；不靠重建分析解卡 |
| RUNNING 长时间无进展 | 租约、心跳、截止、尝试号、模型账本 | 由运行器按检查点恢复，保留原分析 |
| MODEL_NOT_CONFIGURED | 模型必需字段、价格、容量及确认标志 | 补全后按计划预检，再做质量验收 |
| 预算阻断/输出不完整 | 输入大小、token cap、最坏预算、必要后续步骤 | 调整事实范围或经批准调整预算；不能无限重试 |
| ERP 401/403 或范围为空 | 连接、账号、店铺映射、源 profile | 修复权限/映射后重采集并复核旧审批 |
| 新库中全是未知/待补齐 | 业务资料是否真的录入、来源覆盖 | 维护真实资料并采集；不导入旧教学样本填充 |
| 补货数与直觉不一致 | 窗口、可用库存定义、交期、安全天数、供应和装箱 | 对照冻结输入和规则逐项复算 |
| 刷新后旧审批失效 | 是否有业务事实/映射变化，是否仅时间变化 | 依据业务版本判断；实质变化重新审批 |
| OCR 提取差 | 原件清晰度、格式、提取日志、字段合同 | 人工修订并保留原文，重新校验审批 |
| ERP execute 超时 | 原执行记录、单据号、原键回查 | UNKNOWN 继续核对，不能换键重发 |
| 仓库库存没变化 | 动作是建单、审批还是过账 | 完成正确业务节点，核对库存流水 |
| HYBRID 查询失败 | 本机服务、模型/维度、集合、索引代次 | 修复依赖；降级必须可见且不改变证据含义 |
| 知识引用错误或冲突 | 生效版本、适用条件、分块和索引 | 撤销/修复问题材料后重建受影响索引 |
| 广告结果不完整 | 真实字段覆盖、归因窗、成熟度 | 标注缺口，等待成熟或修复来源 |
| Listing 没有发布入口 | 是否已有场景、持久化和平台适配器 | 按第 6 章实施映射；本地 ERP 修改不算平台发布 |
| 平台只有受理回执 | 处理结果和实际内容回查 | 保持处理中；生效且符合目标后才完成 |
| Listing 批量部分成功 | 逐项执行和回执 | 保留成功项，仅对确定可重试项处理 |
| Listing 优化后表现下降 | 观察窗口、流量、库存、价格、广告、季节因素 | 由业务确认新修订或受控恢复，保留版本和观察证据 |

升级排障时至少提供：环境、时间、用户/角色、授权范围摘要、分析/任务/建议/执行 ID、源版本、发布版本、错误码、最后成功步骤、是否可能产生外部写、已做的核对。不能提交密码或完整私有配置。

以下操作不能作为普通恢复手段：清业务表、删除 Docker 卷、直接修改任务租约和状态、清空幂等账本、重新生成执行键重发、无核验地覆盖平台内容。

---


