# 系统架构

当前工程由统一 AI 业务平台 commerce-ai-hub 和独立 ERP agent-erp 组成。前者负责快照、分析、知识检索、建议审批与受控执行，后者持有商品、库存、采购、仓储、订单及业务单据。

## 角色与场景

以[场景注册器](../commerce-ai-hub/src/commerce_hub/bootstrap/profiles.py)为准。

| 角色 | 注册场景 | 职责 |
| --- | --- | --- |
| A03 | REPLENISHMENT、SUPPLY_OPERATIONS | 补货与供给运营 |
| A09 | CX_KNOWLEDGE、SERVICE_OPERATIONS | 客服知识与服务运营 |
| A06 | CONTRIBUTION | 经营贡献 |
| ADS_OPERATIONS | ADS_OPERATIONS | 广告经营 |
| A08 | 六场景的 REVIEW 任务 | 独立审校 |

~~~mermaid
flowchart LR
  UI[统一工作台] --> API[身份 范围 合同校验]
  API --> SNAP[ERP 采集与不可变快照]
  SNAP --> RULE[确定性指标与质量规则]
  RULE --> GRAPH[LangGraph 任务与检查点]
  GRAPH --> MODEL[模型网关]
  MODEL --> REVIEW[A08 独立审校]
  REVIEW --> REPORT[报告与建议]
  REPORT --> HUMAN[人工补齐与审批]
  HUMAN --> EXEC[显式提交 幂等执行 回查]
  EXEC --> ERP[独立 ERP]
  ERP --> SNAP
  API --> KB[知识版本 检索 引用]
  GRAPH --> DB[(Hub MySQL)]
  HUMAN --> DB
~~~

数量、金额和规则结果由程序计算，模型负责解释与引用。缺少业务事实时保留未知，A08 审校与业务审批分别记录。提交时重新校验身份、来源、版本、权限和冻结参数；网络未知结果通过精确回查确认。

## 技术与代码

Python 3.12、FastAPI、SQLAlchemy、MySQL、Alembic、LangGraph，以及 Vue 3、TypeScript、Pinia、Vite。公司知识默认词法检索，可选 Ollama Embedding / Milvus 混合检索。具体依赖版本见工程 pyproject.toml、uv.lock 与前端 package-lock.json。

| 关注点 | 代码位置 |
| --- | --- |
| 应用工厂与 API 路由 | [entrypoints/api](../commerce-ai-hub/src/commerce_hub/entrypoints/api) |
| 配置、场景与依赖装配 | [bootstrap](../commerce-ai-hub/src/commerce_hub/bootstrap) |
| 数据与接口合同 | [contracts](../commerce-ai-hub/src/commerce_hub/contracts) |
| 领域规则与指标 | [modules/domain](../commerce-ai-hub/src/commerce_hub/modules/domain) |
| 图执行、租约、检查点与恢复 | [modules/analysis/runtime](../commerce-ai-hub/src/commerce_hub/modules/analysis/runtime) |
| 模型网关与提示词 | [modules/intelligence](../commerce-ai-hub/src/commerce_hub/modules/intelligence) · [assets](../commerce-ai-hub/assets) |
| 快照和 ERP 接入 | [modules/integrations](../commerce-ai-hub/src/commerce_hub/modules/integrations) |
| 建议与审批 | [modules/collaboration](../commerce-ai-hub/src/commerce_hub/modules/collaboration) |
| 执行及结果回查 | [modules/execution](../commerce-ai-hub/src/commerce_hub/modules/execution) |
| 前端源码 | [frontend/replenishment](../commerce-ai-hub/frontend/replenishment) |
| 持久化与迁移 | [infrastructure](../commerce-ai-hub/src/commerce_hub/infrastructure) · [migrations](../commerce-ai-hub/migrations) |
| ERP | [erp](../agent-erp/erp) · [接口合同](../agent-erp/contracts) |

## 实现边界

代码结构与注册场景是当前范围基线。固定财务/广告报表和默认关闭的 AI 诊断分别验收；经营贡献依赖完整费用事实。知识检索的发布版本和访问范围由实际数据决定。源码存在与历史文档标签不等于生产验收，本次整理未启动业务服务或调用真实模型。

核心工作流、数据模型、接口和故障恢复见[业务与接口设计](contracts-and-workflows.md)；安装和测试见[开发指南](development.md)。
