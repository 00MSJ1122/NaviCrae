# 开发、运行与测试

主线为 commerce-ai-hub + agent-erp。需要 Git、Python 3.12、uv、Docker Desktop，以及 Node.js/npm。依赖版本以工程 pyproject.toml、uv.lock 和前端 package-lock.json 为准。

以下命令用于新克隆后的独立本地演示环境。本次整理没有初始化数据库、调用付费模型或写入 ERP。

## 统一平台

~~~powershell
git clone https://github.com/00MSJ1122/ecommerce-ai-agents.git
cd ecommerce-ai-agents/commerce-ai-hub
uv sync --locked
Copy-Item .env.example .env
~~~

编辑私有 .env：设置 MySQL root、应用账号和三个演示账号的密码；MYSQL_PASSWORD 与 MYSQL_DSN 内的应用密码一致。保留初始配置：MVP_PROVIDER_MODE=replay，各 SOURCE_MODE=fixture，RP_ERP_WRITE_ENABLED=false、BUSINESS_FORMS_ERP_WRITE_ENABLED=false。ALLOWED_ORIGIN 与浏览器地址一致。

为新建的本地演示库初始化：

~~~powershell
docker compose -f compose.agents.yaml -p commerce-agents up -d mysql
uv run alembic upgrade head
uv run hub contracts check --profile cx_mvp
uv run hub demo seed --profile cx_mvp
uv run hub doctor
~~~

首次运行或修改前端后构建：

~~~powershell
cd frontend/replenishment
npm ci
npm run build
cd ../..
uv run uvicorn commerce_hub.entrypoints.api.app:create_app --factory --host 127.0.0.1 --port 8015
~~~

访问 http://127.0.0.1:8015/workbench ，使用本机 .env 配置的身份。默认 EMBEDDED_ANALYSIS_WORKER=true，在 API 进程内启动分析 Worker；独立部署时设为 false，并在另一个终端运行 uv run hub worker analysis --profile cx_mvp。

真实模型需要单独配置供应商、模型、密钥、价格和预算合同，运行 uv run hub model preflight --profile cx_mvp 后再显式使用真实模式。

## 独立 ERP

在仓库根目录另开终端：

~~~powershell
cd agent-erp
uv sync
Copy-Item .env.example .env
~~~

设置 MYSQL_ROOT_PASSWORD、MYSQL_PASSWORD、ERP_DATABASE_URL 和 ERP_ADMIN_PASSWORD。连接串中的应用密码必须与 MYSQL_PASSWORD 一致。

~~~powershell
docker compose up -d mysql
uv run python scripts/initialize.py
uv run uvicorn erp.app:root_app --factory --host 127.0.0.1 --port 8020
~~~

入口为 http://127.0.0.1:8020/lingxing-erp/ ，资料维护页为 /lingxing-erp/manage。新环境从自己的业务主数据开始维护；Hub 接入前设置 ERP_BASE_URL、ERP_CONNECTION_ID、来源模式和登录凭据，并建立 Agent 店铺映射。

start.cmd 与 scripts/run_local.py 是共享 Python 环境和容器已经准备好的本地快捷方式；首次克隆建议按上面的独立环境步骤启动。

## 业务数据与知识资料

ERP 依次维护店铺、仓库与时区、供应商、商品、库存、销售及采购/在途事实。空字段保留未知，明确的 0 才表示零。平台生成建议后经过人工复核与审批，再显式提交 ERP 并保存回执。

公司知识语料位于[docs/company-knowledge](../commerce-ai-hub/docs/company-knowledge/README.md)，属于运行及测试数据；发布版本和权限以实际环境核验。默认词法检索，混合检索按配置另行准备 Ollama / Milvus。任务、审校、预算、幂等与接口详见[核心设计](contracts-and-workflows.md)。

## 测试与检查

Hub 应用库使用 13308，集成测试使用独立 13309，ERP 库使用 13310。测试前在 commerce-ai-hub 目录准备 .env.tests，其中 MYSQL_DSN 只指向 13309 的 commerce_hub_agents 测试库；测试固定 replay/fixture。

~~~powershell
# commerce-ai-hub
docker compose -f compose.tests.yaml -p commerce-agents-tests up -d mysql-test
uv run ruff check src tests evals
uv run mypy src
uv run pytest -q -p no:cacheprovider --basetemp var/pytest-run

# agent-erp
uv run --with pytest --with httpx pytest -q
~~~

ERP 的普通测试使用隔离的临时 SQLite；真实 MySQL 验证脚本与日常业务库操作分开执行。前端检查使用 npm run build。外部模型、外部提交与真实业务签收分别验收，历史记录未纳入本仓库。

评测代码的输出目录 docs/delivery 保留空目录；运行生成的报告和截图默认不入 Git。
