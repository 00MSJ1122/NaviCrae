# e-commerce-demo

跨境电商 AI 业务平台，面向采购、仓储、客服和经营分析团队。项目把业务数据、计算规则和审批记录放在同一条流程里，让使用者能追溯每个数字的来源，也能看清一条建议在什么条件下可以执行。

[快速启动](#快速启动) · [系统架构](docs/architecture.md) · [业务流程与接口](docs/contracts-and-workflows.md) · [开发与测试](docs/development.md)

## 从一笔补货建议开始

**库存缺口是 15 件，为什么建议采购 20 件？** 以仓库自带的 [SKU-A 演示数据](commerce-ai-hub/fixtures/replenishment/skus.json) 为例，先看库存和需求，再看供应商的发货约束。

| 步骤 | 计算依据 | 结果 |
| --- | --- | ---: |
| 可售库存 | 在库 100 件，扣除预留 30 件、冻结 10 件和不可售 5 件 | 55 件 |
| 目标库存 | 日均需求 10 件，覆盖 2 天交期和 7 天安全库存 | 90 件 |
| 净缺口 | 目标 90 件，减去可售 55 件和已有供给 20 件 | 15 件 |
| 建议采购量 | 最低起订 10 件，每箱 10 件，缺口向上取整到 2 箱 | **20 件** |
| 预计采购金额 | 每件 68 元，采购 20 件 | **1,360 元** |

同一组样例还展示了两种需要人工介入的情况。

- **SKU-B 有质量风险。** 20 笔成熟订单里有 2 笔质量投诉，投诉率 10% 超过样例阈值 5%。系统保留 20 件的测算结果，暂停采购建议，等待质量核查。
- **SKU-C 缺少可售库存。** 系统标记缺失字段，等待补齐后再计算。这样可以避免把未知库存当成零，导致超额采购。

[补货计算函数](commerce-ai-hub/src/commerce_hub/modules/domain/metrics/replenishment.py) 使用 `Decimal` 处理数量和金额。[补货评估器](commerce-ai-hub/src/commerce_hub/modules/domain/scenarios/replenishment/evaluator.py) 结合数据完整性和质量规则，判断是否允许生成采购建议。

## 业务场景

平台在[场景注册器](commerce-ai-hub/src/commerce_hub/bootstrap/profiles.py)中定义了六个业务场景。四个领域角色分别处理业务问题，A08 对各场景的模型输出进行独立审校。

| 业务场景 | 角色 | 可以回答的问题 |
| --- | --- | --- |
| 补货测算 | A03 | 哪些 SKU 需要补货？预计到货前会不会断货？ |
| 供给运营 | A03 | 到仓数量和质检记录是否一致？哪些单据需要补齐？ |
| 客服知识 | A09 | 这笔退货适用哪条政策？对应哪个版本的原文？ |
| 服务运营 | A09 | 哪些订单存在履约异常？售后反馈是否集中在同一类问题上？ |
| 经营贡献 | A06 | 收入扣除已知费用后剩余多少？缺少哪些费用会影响结论？ |
| 广告经营 | ADS_OPERATIONS | 花费和转化表现如何？哪些指标值得进一步排查？ |

财务与广告固定报表由程序计算，AI 诊断默认关闭。经营贡献按已纳入的收入和费用计算，不能直接用作净利润。

## 系统如何处理一条建议

```mermaid
flowchart TD
    A["ERP 或演示数据"] --> B["校验访问范围并保存数据快照"]
    B --> C{"业务数据是否齐全？"}
    C -->|缺失| D["列出缺项，等待补录"]
    D --> B
    C -->|齐全| E["计算指标并检查质量规则"]
    E -->|有质量风险| F["保留测算结果，暂停采购"]
    E -->|允许建议| G["生成解释并引用证据"]
    G --> H["A08 独立审校"]
    H -->|通过| I["业务人员复核与审批"]
    H -->|未通过| J["标记问题，等待复核"]
    I -->|批准后手动提交| K["复查权限、版本和写入开关"]
    K -->|校验通过| L["提交 ERP 并保存回执"]
    L -->|结果未知| M["按原单号只读核对"]
```

A08 检查解释和引用是否符合证据，采购决定由业务人员审批。审批通过后仍需手动提交。遇到网络超时，平台保留执行记录，通过原单号查询结果，避免重复下单。

## 快速启动

以下使用 PowerShell，在本机启动统一工作台。准备 Git、Python 3.12、uv、Docker Desktop 和 Node.js（含 npm）。默认使用样例数据和模型回放，首次体验无需配置模型密钥或启动独立 ERP。

### 1. 获取代码并创建本地配置

```powershell
git clone https://github.com/00MSJ1122/e-commerce-demo.git
cd e-commerce-demo/commerce-ai-hub
uv sync --locked
Copy-Item .env.example .env
```

编辑刚创建的 `.env`，替换以下密码。完整选项见[配置示例](commerce-ai-hub/.env.example)。

| 配置项 | 如何填写 |
| --- | --- |
| `MYSQL_ROOT_PASSWORD`、`MYSQL_PASSWORD` | 分别设置数据库管理员和应用用户密码 |
| `MYSQL_DSN` | 将连接串中的密码替换为应用用户密码，保留端口 `13308` |
| `DEMO_PASSWORD_A`、`DEMO_PASSWORD_B`、`DEMO_PASSWORD_APPROVER` | 为三个演示账号分别设置密码，建议每个至少 8 个字符 |

保留 `MVP_PROVIDER_MODE=replay` 和各数据来源的 `fixture` 设置。补货与仓储表单的 ERP 写入开关默认关闭。

### 2. 初始化演示库并启动工作台

在 `commerce-ai-hub` 目录执行以下命令。首次安装依赖和构建前端可能需要几分钟。

```powershell
docker compose -f compose.agents.yaml -p commerce-agents up -d --wait mysql
uv run alembic upgrade head
uv run hub contracts check --profile cx_mvp
uv run hub demo seed --profile cx_mvp

cd frontend/replenishment
npm ci
npm run build
cd ../..

uv run uvicorn commerce_hub.entrypoints.api.app:create_app --factory --host 127.0.0.1 --port 8015
```

### 3. 登录并检查运行状态

打开[统一工作台](http://127.0.0.1:8015/workbench)，使用默认用户名 `support-a` 和本地设置的 `DEMO_PASSWORD_A` 登录。可从[补货工作台](http://127.0.0.1:8015/workbench/replenishment)开始查看库存与建议。

| 检查入口 | 正常情况下可以看到 |
| --- | --- |
| [服务存活](http://127.0.0.1:8015/health/live) | `status` 为 `UP` |
| [依赖就绪](http://127.0.0.1:8015/health/ready) | `mysql` 和 `privateArtifacts` 均为 `READY` |
| [运行能力](http://127.0.0.1:8015/health/capabilities) | 已启用场景、模型模式、数据来源及检索方式 |

需要维护自己的店铺、商品和单据时，按[独立 ERP 启动说明](docs/development.md#独立-erp)配置端口 `8020` 的服务，再建立店铺映射。

## 开发与测试

| 目录 | 主要内容 |
| --- | --- |
| [commerce-ai-hub](commerce-ai-hub) | FastAPI 服务、LangGraph 任务编排、MySQL 检查点与执行记录 |
| [前端工作台](commerce-ai-hub/frontend/replenishment) | Vue 3、TypeScript、Pinia 和 Vite |
| [agent-erp](agent-erp) | 商品、店仓、库存与单据管理，以及 [ERP 接口合同](agent-erp/contracts) |
| [测试用例](commerce-ai-hub/tests) | 领域规则、接口集成和端到端流程 |

要复核开头的补货逻辑，在 `commerce-ai-hub` 目录运行下面的纯规则测试。该命令跳过全局数据库配置，只用于这个独立测试文件。

```powershell
uv run pytest --noconftest -q tests/replenishment/test_metrics_replenishment.py
```

完整测试使用独立的 MySQL 测试库（端口 `13309`）。请先按[开发指南](docs/development.md#测试与检查)配置 `.env.tests`。应用库（`13308`）和 ERP 库（`13310`）各自独立。
