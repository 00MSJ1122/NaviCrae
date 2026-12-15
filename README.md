# NaviCrae

跨境电商 AI 业务平台。

基于 ERP 事实、确定性规则、证据引用、AI 解释、独立审校与人工审批的电商业务系统，覆盖补货、库存、采购、仓储履约、客服知识、评论及经营分析。

| 工程 | 职责 |
| --- | --- |
| [commerce-ai-hub](commerce-ai-hub/README.md) | 当前统一 AI 平台：工作台、快照、分析、知识、审批与执行 |
| [agent-erp](agent-erp/README.md) | 配套独立 ERP：主数据、库存与业务单据 |

## 设计与开发文档

- [系统架构与代码导航](docs/architecture.md)
- [核心业务、Agent 运行与接口设计](docs/contracts-and-workflows.md)
- [环境准备、运行和测试](docs/development.md)

主要技术：Python 3.12、FastAPI、SQLAlchemy、MySQL、Alembic、LangGraph、Vue 3、TypeScript、Vite。角色和六个场景以[注册器](commerce-ai-hub/src/commerce_hub/bootstrap/profiles.py)为准。

数量与金额由程序计算，模型解释引用证据；A08 独立审校与业务审批分别记录，外部提交受权限、来源版本、写开关和幂等控制。

仓库仅保留当前代码、测试、依赖锁文件、配置示例和必要设计/开发文档。运行所需提示词、接口合同、示例数据与知识库语料随代码保留。历史原型、面试题、旧版图集、重复交付记录和私人资料留在本地。

真实配置放在各工程私有 .env 中。示例默认 replay/fixture 并关闭外部写入；本次整理未重跑依赖数据库的完整回归或生产业务验收。
