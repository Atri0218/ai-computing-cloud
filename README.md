# 智算云·算力与数据中心运营管理平台

基于 FastAPI + Vue 3 的算力与数据中心运营管理平台：覆盖设备管理、资源池与配额、
任务调度、计费、能效、告警、机构管理，以及三个业务 Agent（任务处置 / 告警闭环 / 运营协同）与 RAG 知识库。

> 项目三多智能体实现、流程图、演示输入和代码阅读索引见
> [`docs/项目三-多智能体实现说明.md`](docs/项目三-多智能体实现说明.md)。

## 特性

- **分层架构**：Router → Service → Repository → Model，调用方向单向，禁止反向依赖。
- **统一契约**：`{code, message, data}` 响应信封 + 分页信封 `items/total/page/page_size`。
- **权限与数据隔离**：RBAC 权限码控制接口入口，`customer_scope` 控制行级可见范围。
- **资源池与配额**：GPU/CPU 混合池、客户配额、缩容保护、占用中禁止改型。
- **三个业务 Agent**：ReAct 任务处置、LangGraph 告警闭环、Router + Skill 运营协同；写操作统一走待确认处置单，执行后回查验证。
- **RAG 知识库**：三个 Agent 的共同知识底座，按 Skill 隔离知识范围；向量 + BM25 + RRF 混合检索。
- **安全**：Argon2id 口令哈希、双 token 与 token_version 作废、演示口令随机生成。

## 技术栈

后端：Python 3.12 · FastAPI · SQLAlchemy 2.0 async · aiomysql · Alembic · Pydantic v2 · uv · Ruff · pytest
前端：Vue 3 · Vite · Element Plus · Pinia · Axios
Agent：LangGraph · MCP（stdio / HTTP）· Function Calling · Dify（可选）· LangSmith（可选）
检索：Ollama bge-m3 · Chroma · 混合检索（向量 + 关键词 + RRF）
存储：MySQL（业务真源）· Chroma（派生索引）

## 架构

> 数据库按本地 MySQL 落地：连接参数全部放在 `.env.dev`（口令只写在本机文件里，
> 仓库只提交 `.env.example`，其中 `DB_PASSWORD` 留空）。库名 `ai_cloud`。
> 驱动与参数集中在 `app/core/config.py` 的 `sqlalchemy_database_uri`；如要回到 PostgreSQL，
> 只需把 `aiomysql` 换成 `asyncpg` 并用 `DATABASE_URL` 覆盖 DSN，业务代码零改动。

```
Router(接口层)  ->  Service(业务层)  ->  Repository(数据层)  ->  Model(实体层)
```

| 层 | 职责 | 禁止 |
| --- | --- | --- |
| Router | 参数校验、鉴权声明、响应组装 | 写 SQL、直接持有 Session、跨模块业务判断 |
| Service | 业务规则、状态机、事务编排 | 持有 Session、写 SQL、感知 HTTP |
| Repository | 单表/聚合查询与持久化 | 写业务规则、抛业务异常（NotFound 除外） |
| Model | 表结构与关系 | 放业务逻辑 |

调用方向只能自上而下，禁止反向依赖（Model 不认识 Service，Repository 不认识 Router）。

## 三个 Agent 解决的痛点

三个 Agent 都调用同一套 RAG 与工具网关，但知识范围和工具白名单互相隔离；所有写操作先落
`t_agent_action` 待确认单，用户确认后才执行，执行完重新查询验证。

| Agent | 架构 | 解决的痛点 | 实际产物 |
| --- | --- | --- | --- |
| 算力任务处置助手 | ReAct | 任务排队/失败/异常时，运维要在任务、资源池、设备几个页面来回查，判断慢且容易误操作；缺少「查现状 → 对规则 → 再处置」的可解释链路 | 取消、调优先级、暂停/恢复调度、跨池迁移 |
| 告警闭环助手 | LangGraph Plan & Execute | 报障、告警、关联任务、设备信息散在不同表，分诊靠人肉拼上下文，容易漏查关联任务或猜设备；处理完也没有回查验证 | 驳回报障、转正式告警、关闭告警 |
| 智算云运营协同助手 | Router + Skill | 容量、账单、绿色算力三块的知识与工具边界不同，一个通用助手容易串线；扩容靠拍脑袋、对账靠翻单、节能建议不可执行 | 扩容申请、对账异常单、可下载的绿色算力优化建议书 |

### 1. 算力任务处置助手（ReAct）

痛点：任务卡在排队、运行异常或失败时，排障要跨任务、资源池、设备多个页面查，判断依据散落；
人工直接改状态又容易越权或漏释放算力。

做法：模型按 `get_job_status → get_pool_status → search_knowledge` 循环取证，
再决定不处置、取消、调优先级、暂停/恢复或迁移；每一步工具调用、参数和真实结果都进轨迹。
普通客户只能取消本人任务，不能调优先级或操作他人任务。

### 2. 告警闭环助手（LangGraph）

痛点：报障与告警是两条线，关联任务、设备归因、历史处理记录分散；分诊人常常「看到报障就转告警」
或直接关闭，缺少证据链，事后也无法复核。

做法：`plan → execute → replan → assess → propose → summarize`。Planner 先选查询，
Executor 执行后 Replanner 补查依赖数据（例如先取报障里的 `job_no` 再查任务状态），
Assess 再依据真实观测和 RAG 决定驳回、转告警、关闭或追问。没有监控/维护证据时不允许声称设备已恢复；
客户侧不暴露具体设备，设备归因由运维结合台账、监控或日志认定。

### 3. 智算云运营协同助手（Router + Skill）

痛点：容量、对账、绿色算力是三种不同工作，知识和工具边界不同；做成一个「万能助手」会互相串线，
做成三个独立入口又增加使用成本。

做法：Router 先判意图并给出置信度，再路由到独立 Skill：

| Skill | 解决什么 | 产物 |
| --- | --- | --- |
| `capacity_action` | 扩容靠拍脑袋：按订单 `job_id` 关联任务，算最近 30 天每日 GPU 并发峰值，对比 7 天趋势并加 10% 安全缓冲，只有预测峰值超过总容量才建议扩容 | 扩容申请（不改 `total_gpu`，也不声称服务器已上架） |
| `reconciliation` | 对账靠手工翻任务与订单：按任务、订单、账单逐笔核对，差异落异常单 | 对账异常单 |
| `green_optimization` | 节能建议不可执行：取真实池利用率与全中心 PUE，调 Dify 生成分析，服务端合成完整 Markdown | 可下载的优化建议书 |

### 共同的安全边界

- 每次运行最多 5 次工具调用；相同工具 + 相同参数成功执行后拒绝重复调用。
- 工具参数经 Pydantic 校验，客户数据作用域由服务端 token 决定，模型不能传 `customer_id` 越权。
- 处置单 10 分钟有效；确认时再次校验操作人、角色、目标状态，执行后回查写入 `verification`。
- SSE 事件固定为 `started → step × N → final → done`，异常走 `error`，不伪造 `done`。

## 快速开始（本地 MySQL）

```bash
# 0) 配置：复制示例并填好 DB_* 与 JWT_SECRET_KEY（真实口令只留在本机）
cp .env.example .env && cp .env.example .env.dev

# 1) 依赖（uv 管理，勿用 pip）
uv sync

# 2) 建库（读 .env.dev 的 DB_* 配置，当前库名 ai_cloud）
uv run python scripts/create_db.py

# 3) 建表（迁移脚本由 alembic 生成，勿手工改表）
uv run alembic upgrade head

# 4) 种子账号：口令随机生成并在控制台打印（也可在 .env 里设 SEED_ADMIN_PASSWORD）
uv run python scripts/seed_user.py

# 5) 启动（端口 8000：frontend/.env.development 的代理目标就是它，换端口前端会一直 502）
uv run uvicorn app.main:app --reload --port 8000
# 打开 http://127.0.0.1:8000/docs
```
> 启动前先确认 8000 没有被**旧进程**占用：`netstat -ano | findstr :8000`，
> 再用 `taskkill /PID <pid> /F` 结束。旧后端进程可能仍在服务**改动前的代码**，
> 表现为"改了没生效"（登录/注册返回"服务异常"，日志里是 `Unknown database 'ai cloud'`
> ——那是库名还写着带空格旧值时留下的）。

## 常用命令

```bash
uv run uvicorn app.main:app --reload       # 本地开发（端口见"快速开始"，当前为 8000）
uv run alembic revision --autogenerate -m "描述"   # 生成迁移
uv run alembic upgrade head                # 执行迁移
uv run pytest                              # 测试（无 MySQL 时集成测试自动 skip）
uv run ruff check . && uv run ruff format . # 代码规范
uv run python scripts/kb_ingest.py --help  # 知识库入库
uv run python scripts/kb_eval.py --retrieval-only  # 检索评估（只测召回，不花生成 token）
uv run python scripts/kb_eval.py           # 检索 + 问答评估，报表覆盖写 eval/检索评估报告.md
```

## 前端启动（frontend/）

Vue 3 + Vite + Element Plus 单页应用，接口全部走同源 `/api/v1`，
由 Vite 开发代理打到 `http://127.0.0.1:8000`（配置在 `frontend/.env.development`，
所以后端必须在 8000，换端口只会得到一片 502）。

```bash
cd frontend                # 仓库根目录没有 package.json，必须先 cd 进来
cp .env.example .env.development  # 按需改代理目标与演示口令
npm install                # 装依赖
npm run dev                # 启动（等价于直接跑 vite）
```

端口 5173、自动开浏览器、`/api` 代理目标都写在 `frontend/vite.config.js` 和
`frontend/.env.development` 里，命令行不用再加参数。PyCharm 里已放了个共享运行配置
`.idea/runConfigurations/npm_dev_5173.xml`（叫「前端 :5173」），第一次跑需要在
Settings → Languages & Frameworks → Node.js 指到本机的 `node.exe`。

打开 http://127.0.0.1:5173，用种子脚本打印的管理员口令登录（本地种子账号，见"认证与密钥"）。

## 验证（必过项自查，对应评分表 3.3）

`tests/test_mandatory_items.py` 覆盖四条必过项。它写在一个独立的 `ai_cloud_test` 库里
（表由测试自己建，演示库 `ai_cloud` 一行都不碰），连不上 MySQL 时整模块 skip：

| 必过项 | 测试 | 断言内容 |
| --- | --- | --- |
| 1 应用可启动、核心实体 CRUD 完整 | `test_device_crud_roundtrip`、`test_pool_crud_roundtrip` | 新增→列表→按条件筛选→详情→修改→删除→删后 404；分页信封 `items/total/page/page_size` 齐全且筛选真的生效 |
| 2 重启后数据不丢 | `test_data_survives_engine_restart` | 换一套全新连接池与全新 app 再读一次：NullPool 不留空闲连接，读得到才说明数据在磁盘上而不是在内存对象里 |
| 3 非法输入 / 业务约束被正确拒绝 | `test_illegal_input_rejected`（4 例参数化）、`test_business_constraints_rejected`、`test_pool_capacity_guards`、`test_user_delete_respects_billing_history` | 422 + 业务码 10002 + 非空可读消息（字典外枚举、短编码、越上界）；409 + 10009（设备编码唯一、任务 GPU/CPU 同时为 0、订单状态跳级与回退、结算后整行锁定、缩容到已用量以下、占用中改池类型、删除有历史任务/有用量的父行） |
| 4 未登录拒绝、口令不明文 | `test_unauthenticated_requests_rejected`、`test_low_privilege_token_rejected`、`test_passwords_are_argon2id_and_never_returned`、`test_register_cannot_grant_admin`、`test_wrong_password_rejected`、`test_logout_invalidates_old_token` | 六条业务路由无 token 一律 401 且走统一信封；真 token 权限不足是 403；库里每行都是 `$argon2id$` 且不含明文；用户列表响应里没有口令字段；注册塞 `role=admin` 仍是客户；登出后旧 token 立刻 401 |

```bash
uv run pytest -q                                 # 全量（当前 337 条，其中 27 条必过项走真库）
uv run pytest tests/test_mandatory_items.py -v   # 只跑必过项
```

> `ai_cloud_test` 只是测试落地用的库，可以随时 `DROP DATABASE ai_cloud_test`——
> 下次跑测试会自动重建。演示库永不接受 DDL/DML，测试文件里也没有任何指向它的 URL。

## 演示动线（评分表 3.5）

登录 → 新增设备 → 查询列表 → 按类型筛选（`device_type=gpu`）→ 修改状态 →
提交一次非法输入（`device_type=cpu`：422，消息直接点名合法取值）→ 删除记录 →
重启后端再查这条记录（已消失，且原有记录仍在）→ 不带 token 请求 `/api/v1/devices`（401）。

## API 端点

所有业务接口挂在 `/api/v1` 下，统一响应信封 `{code, message, data}`；`/docs` 仅在非 prod 开放。

| 类别 | 代表端点 |
| --- | --- |
| 认证 | `POST /auth/register`、`POST /auth/login`、`GET /auth/me`、`POST /auth/logout` |
| 设备与资源池 | `GET/POST /devices`、`GET/POST /pools`、`GET /pools/{id}/quotas` |
| 任务与计费 | `POST /jobs`、`PATCH /jobs/{id}/status`、`GET /billing/orders`、`GET /billing/summary` |
| 看板与能效 | `GET /dashboard/overview`、`GET /energy/*`、`GET /alerts` |
| 知识库与对话 | `/kb/*`、`/chat/*` |
| 机构与用户 | `GET /users`、`GET /orgs` |
| Agent 控制台 | `/agents/*` 流式运行、`/agent-actions/*` 待确认/确认/撤销、处置单台账 |

完整操作清单以运行中的 `GET /openapi.json` 为准。

## 环境配置

复制 `.env.example` 为 `.env` 与 `.env.{dev|test|prod}`，通过 `APP_ENV` 切换；
`app_env=prod` 时自动关闭 `/docs`、收敛错误信息。

## 认证与密钥

- 口令只存 Argon2id 哈希（`app/core/security.py`），库里没有任何明文密码列，
  重置/改密也只写哈希；`.env` / `.env.dev` 已在 `.gitignore` 内，仓库只提交 `.env.example`。
- `JWT_SECRET_KEY` **没有默认值**：`app/core/config.py` 的 `_guard_jwt_secret` 会在启动时拦下
  占位值和长度不足 32 的密钥——`prod` 直接拒绝启动，`dev/test` 换成进程内随机串并告警
  （代价是重启后需要重新登录，所以本机要在 `.env.dev` 里固化一个）。
  生成方式：`python -c "import secrets; print(secrets.token_hex(32))"`。
- 双 token：access 30 分钟、refresh 7 天，登出与改密通过 `tv`（token_version）自增作废旧 token。
- 演示账号（管理员 `admin` 与种子客户）由 `scripts/seed_*.py` 写进本地库，
  口令在种子脚本运行时随机生成并只打印一次；需要固定口令时，在 `.env` 里设置
  `SEED_ADMIN_PASSWORD` / `SEED_DEMO_PASSWORD`（`.env.example` 中有占位说明）。
  它们只用于本机演示，不是任何真实系统的凭据。

## 数据设计与持久化（对应评分表"数据设计与持久化"）

12 张表：设计文档第四章的 8 张（`t_user`/`t_device`/`t_resource_pool`/`t_compute_job`/
`t_energy_metric`/`t_billing_order`/`t_device_metric`/`t_alert`）全部落地，另加 4 张扩展表
（RAG 与会话历史的 `t_kb_document`/`t_chat_session`/`t_chat_message`，机构管理的 `t_org`）。

- **与文档的三处有意偏离**（都在模型注释里写了理由）：状态列用 `VARCHAR` 存英文码而不是文档的
  `TINYINT`，取值集合与文档字典一一对应，便于答辩时逐条对照；口令列 `VARCHAR(255)` + Argon2id
  而不是文档的 `VARCHAR(128)` + BCrypt；时间戳用 `TimestampMixin` 给每张表统一 `created_at/updated_at`
  （文档只在 `t_user` 写了 `updated_at`）。
  金额与 PUE 全是 `DECIMAL`，实测 12 张表没有任何 `FLOAT/DOUBLE` 列。
- **约束**：主键自增、文档里声明的 5 个唯一键（`username`/`device_code`/`pool_code`/`job_no`/`order_no`）
  全部存在；`t_energy_metric` 额外有 `idx_energy_date` 唯一索引（一天一条，服务层配套 upsert）。
  所有引用列都带外键，只有 `t_user.org_id` 与 `t_device.rack_id` 没有。`t_org` 是补出来的：
  文档第四章只给了 `org_id` 这一列，没说这个 ID 是谁，机构管理页需要一个能改名称与说明的档案。
  补了表也不给 `org_id` 加外键——加的那一刻存量行指向不存在的机构，MySQL 直接 1452 让迁移失败，
  所以存在性改由服务层守：`app/services/org.py::assert_org_exists` 在写用户时校验，删除机构时按成员计数报 409。
  `rack_id` 是机柜编号字符串，机柜视图按它分组，没有独立的机柜表。
- **外键删除策略按"这份数据能不能跟着父行走"分三种**：
  `t_compute_job.pool_id`、`t_billing_order.{customer_id,job_id}`、`t_compute_job.customer_id` 是
  `RESTRICT`（任务与订单是用量与账单的事实来源，不能随父行消失）；
  `t_device_metric.device_id`、`t_alert.device_id`、`t_chat_message.session_id`、`t_chat_session.user_id`
  是 `CASCADE`（附属数据）；`t_alert.handler_id`、`t_kb_document.created_by` 是 `SET NULL`（引用型字段，
  人不在了还要留痕）。
- **删不掉的要说清为什么删不掉**：撞到 `RESTRICT` 之前，服务层先数出关联行数再报 409——
  `app/services/resource_pool.py` 的"资源池下仍有 N 个历史任务"、`app/services/user.py` 的
  "该用户下有 N 个任务、M 笔订单…如需停用请把状态改为 disabled"，而不是把数据库那句 1451 兜成
  一句笼统的"存在关联引用"。同一文件里还有缩容保护（总量不得小于已用量）与占用中禁止改类型。
- **ORM 关系只声明有读取方的那一条**：全库唯一保留的是 `ComputeJob.pool`（`lazy="selectin"`，
  队列视图要显示池名）。`ResourcePool.jobs` 这类反向 to-many 已删除——它让 `GET /pools` 每次
  都多捞一遍任务表。`tests/test_model_relationships.py` 用结构断言钉住这条清单（模型清单取自
  `Base.registry`，新增模型自动纳入）。
- **事务边界：写完即提交，不等请求收尾。** `get_uow` 在 `yield` 之后还留了一次兜底提交，
  但 FastAPI 把依赖收尾排在**响应交付之后**，只靠它会出现"客户端已收到 200、事务还没落"的空档，
  行锁也会被响应的序列化时间拖长。所以扫出来的 27 个写方法里，26 个自带
  `await self._uow.commit()`（约定与 `DeviceService.update_device` 一致：先提交再构造出参，
  `expire_on_commit=False` 保证提交后对象仍可读），唯一例外是私有辅助
  `compute_job._release`——它只改占用，提交点由调用方 `update_status` 划定，
  在守卫的白名单里写着理由。三处收益最明显的：
  `compute_job.submit` 提交点放在扣减之后、构造响应之前，让 `FOR UPDATE` 行锁尽早释放；
  `kb._ingest_path` 先把 `processing` 台账提交一次，再去调 Ollama 算向量（一次几十秒），
  不把 MySQL 事务横跨网络调用；`kb` 入库失败时补偿删除该篇已写入 Chroma 的部分向量，
  因为检索只看向量库、不看台账状态，留着半成品切片等于往答案里喂未完成的文档。
  `tests/test_transaction_boundaries.py` 用 AST 扫服务源码钉住这条约定（不连库，
  并先断言扫描本身找到了 ≥26 个写方法，防止规则失效后假绿）。
- **迁移**：`alembic/versions` 共 6 个版本、单 head；`uv run alembic check` 输出
  `No new upgrade operations detected.`，即模型与演示库结构无漂移。

## 数据隔离（读侧）

权限码只管"能不能进这个接口"，进来之后能看到哪些行由 `app/api/deps.py` 的
`customer_scope(user)` 决定：customer 角色一律锁到本人 ID，其余角色返回 `None` 不额外限制。
所以客户在列表接口里显式传 `?customer_id=<别人>` 也不会越权——参数被作用域覆盖。

- 列表与详情：`/jobs`、`/jobs/{id}`、`/billing/orders`、`/billing/statements`、`/billing/summary`
  走 `customer_scope`；单条详情再用 `assert_owner` 兜住，读别人的订单返回 404 而不是 403，
  避免用状态码差异枚举出"这个 ID 确实存在"。
- 聚合看板：`/dashboard/overview` 是按整表算的（设备状态、资源池利用率、告警、PUE、任务吞吐），
  而 `dashboard:view` 同时授给了客户角色——客户登录后总要有个首页。所以隔离做在
  `app/services/dashboard.py`：传入 `customer_id` 时只算本人任务的两个聚合，
  平台侧仓储一次都不碰，其余字段返回空态（键保留，前端共用同一份结构）。
  前端 `frontend/src/views/dashboard/IndexView.vue` 同步隐藏平台侧卡片，客户看到的是"我的…"口径。
- 角色边界：客户拿 403（业务码 10003）的路由有 `/users`、`/users/customer-options`、`/orgs`、
  `/devices`、`/pools`、`/energy/*`、`/alerts`、`/kb/*`、`/chat/*`。

## 已踩过的坑（解决方案见对应文件注释）

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 启动即退出 `ConnectionRefusedError` | lifespan 里 DB 探活硬失败 | `app/db/session.py` 改为告警不阻断 |
| alembic 报 GBK 解码错误 | alembic.ini 含中文，按系统 locale 读取 | `alembic.ini` 只允许 ASCII |
| alembic 报 `invalid interpolation syntax` | DSN 的 `%20` 被 configparser 当插值 | `alembic/env.py` 直接从配置取 DSN，不写 ini |
| alembic 报 `Can't locate timezone: Asia/Shanghai` | Windows Python 无 tzdata | 不配置 `timezone` |
| 脚本退出报 `Event loop is closed` | aiomysql 清理协成晚于事件循环关闭 | 脚本 `finally` 里 `await dispose_engine()` |

## 项目结构

```
app/                    # 后端：api / services / repositories / models / core / schemas
├── api/v1/endpoints    # 路由，只做转发与响应组装
├── services            # 业务规则、状态机、事务编排
├── repositories        # SQL 与持久化
├── models              # ORM 实体
├── core                # 配置、安全、响应封装、分页、权限
├── agents              # 三个 Agent：ReAct / LangGraph / Router+Skill、工具网关、MCP Client
└── schemas             # Pydantic 出入参
mcp_server/             # 独立 MCP Server（:8010），暴露任务/池/账单/告警工具
frontend/               # Vue 3 + Vite + Element Plus 前端
├── src/api             # axios 封装与接口层
├── src/stores          # Pinia 全局状态
└── src/views           # 页面
alembic/versions/       # 迁移脚本（单 head）
scripts/                # 建库、种子、知识库入库/评估脚本
tests/                  # 23 个测试模块（必过项、事务边界、模型关系等）
docs/                   # 多智能体实现说明
eval/                   # 检索/问答评估报表
data/                   # 本地知识库语料与上传件（gitignore）
.env.example            # 环境变量模板；真实 .env* 不入库
ARCHITECTURE.md         # 分层依赖与决策取舍
```

## 已知局限

- 演示数据由种子脚本生成，仅用于本机联调/答辩，不是生产数据。
- 向量库 Chroma 为派生索引，可重建；真实语料与上传件不入库。
- 无 Docker Compose 一键编排，启动按 README 分步执行。
- 界面截图/演示视频未随仓库分发，以本地启动后的页面为准。
- 必过项测试依赖本地 MySQL，连不上时自动 skip。
- Agent 告警分诊的 `AGENT_TRIAGE_DEMO_MODE=true` 仅用于课程演示，生产应关闭；
  Dify / LangSmith 未配置时，对应能力降级，不影响主链路。

## License

个人学习与课程设计项目。业务代码可在本机自由使用与修改；
数据中若含第三方资料，版权归原作者所有。仓库不分发任何真实凭据。
