# 配套独立 ERP

维护商品、店仓、供应商、库存、采购、签收、质检、出入库、订单履约和本地业务单据。通过受控接口供统一 AI 平台查询与提交。

- [安装、配置、启动和测试](../docs/development.md)
- [业务与接口设计](../docs/contracts-and-workflows.md)
- [接口合同](contracts)

私有环境配置从 .env.example 复制。ERP 工作台默认 http://127.0.0.1:8020/lingxing-erp/ ，维护页为 /lingxing-erp/manage。系统不会用模型补造缺失业务事实；平台审批后仍需显式提交并回查业务结果。
