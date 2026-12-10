# 架构说明

本文记录分层依赖规则与关键取舍。README 面向使用者，本文面向改代码的人。

## 分层与依赖方向

```
Router(接口层)  ->  Service(业务层)  ->  Repository(数据层)  ->  Model(实体层)
```

| 层 | 职责 | 禁止 |
| --- | --- | --- |
| Router | 参数校验、鉴权声明、响应组装 | 写 SQL、直接持有 Session、跨模块业务判断 |
| Service | 业务规则、状态机、事务编排 | 持有 Session、写 SQL、感知 HTTP |
| Repository | 单表/聚合查询与持久化 | 写业务规则、抛业务异常（NotFound 除外） |
| Model | 表结构与关系 | 放业务逻辑 |

调用方向只能自上而下。Model 不认识 Service，Repository 不认识 Router。
跨层只通过 Pydantic schema 与显式接口传值，不把 ORM 实体直接透出到响应。

## 统一响应与分页

- `app/core/response.py` 的 `UnifiedApiRoute` 把所有响应包成 `{code, message, data}`。
- `app/core/pagination.py` 的 `PaginationParams` / `get_pagination` 经 `app/api/deps.py` 的
  `PaginationDep` 全局复用；分页信封固定在 `app/schemas/common.py` 的 `Page[T]`：
  `items / total / page / page_size`。
- 业务异常统一走 `code` + 可读 `message`，不把数据库错误原文抛给前端。

## 配置与环境

- 配置唯一入口是 `app/core/config.py`；`pydantic-settings` 从 `.env` 与 `.env.{APP_ENV}` 读取，
  后者覆盖前者。仓库只提交 `.env.example`，真实 `.env*` 全部 gitignore。
- `JWT_SECRET_KEY` 无默认值：prod 缺密钥直接拒绝启动，dev/test 用进程内随机串并告警。
- DSN 由 `sqlalchemy_database_uri` 单点生成；MySQL 是唯一业务真源，Chroma 是可重建的派生索引。

## 事务边界

**写完即提交，不等请求收尾。** FastAPI 把依赖收尾排在响应交付之后，只靠 `get_uow` 的兜底提交
会出现「客户端已收到 200、事务还没落」的空档，也会把行锁拖长。因此 27 个写方法里 26 个自带
`await self._uow.commit()`；唯一例外是私有辅助 `compute_job._release`，提交点由调用方
`update_status` 划定。`tests/test_transaction_boundaries.py` 用 AST 扫描钉住这条约定。

两处特殊处理：
- `kb._ingest_path` 先把 `processing` 台账提交，再调 Ollama 算向量，不让 MySQL 事务横跨网络调用。
- kb 入库失败时补偿删除已写入 Chroma 的部分向量，避免检索端读到未完成文档。

## 数据隔离

权限码只决定「能不能进接口」，进来后能看到哪些行由 `app/api/deps.py` 的 `customer_scope(user)`
决定：customer 锁到本人 ID，其余角色返回 `None` 不限制。列表与详情再以 `assert_owner` 兜底，
读别人订单返回 404 而不是 403，避免状态码差异枚举 ID 是否存在。

聚合看板 `/dashboard/overview` 本来按整表算，但 `dashboard:view` 也授给了客户。隔离做在
`app/services/dashboard.py`：传 `customer_id` 时只算本人任务，平台侧仓储一次都不碰，
其余字段保留空键，前端共用同一份结构。

## 外键删除策略

按「这份数据能不能跟着父行走」分三种：

- `RESTRICT`：`t_compute_job.pool_id`、`t_billing_order.{customer_id,job_id}`、
  `t_compute_job.customer_id`——用量与账单是事实来源，不能随父行消失。
- `CASCADE`：`t_device_metric.device_id`、`t_alert.device_id`、`t_chat_message.session_id`、
  `t_chat_session.user_id`——附属数据。
- `SET NULL`：`t_alert.handler_id`、`t_kb_document.created_by`——引用型字段，人不在了还要留痕。

撞到 `RESTRICT` 前服务层先数关联行再报 409，把数据库 1451 兜成可读原因；同一层还有缩容保护
（总量不得小于已用量）与占用中禁止改池类型。

## ORM 关系

全库唯一保留的 ORM 关系是 `ComputeJob.pool`（`lazy="selectin"`，队列视图要显示池名）。
`ResourcePool.jobs` 这类反向 to-many 已删除——它让 `GET /pools` 每次多捞一遍任务表。
`tests/test_model_relationships.py` 从 `Base.registry` 取模型清单做结构断言，新增模型自动纳入。

## RAG 知识库

链路：文档 → 分块 → bge-m3 向量化 → Chroma；检索走向量 + 关键词 + RRF 融合。
Chroma 与上传件都是派生/本地数据，`data/` 与 `chroma_db/` 均 gitignore，可全量重建。
评估脚本 `scripts/kb_eval.py` 支持 `--retrieval-only`，只测召回不花生成 token。

## 测试分层

- `tests/test_mandatory_items.py`：四条必过项，使用独立的 `ai_cloud_test` 库，演示库不接受 DDL/DML。
- `tests/test_transaction_boundaries.py`：AST 扫描事务提交约定，不连库。
- `tests/test_model_relationships.py`：ORM 关系结构断言。
- 其余模块覆盖权限、隔离、业务约束与迁移一致性。无 MySQL 时集成测试自动 skip。

## 已知取舍

- 状态列用 `VARCHAR` 存英文码而不是文档里的 `TINYINT`，便于逐条对照字典。
- 口令列 `VARCHAR(255)` + Argon2id，而不是文档的 `VARCHAR(128)` + BCrypt。
- 所有表统一有 `created_at/updated_at`（`TimestampMixin`）。
- 金额与 PUE 全用 `DECIMAL`，没有 `FLOAT/DOUBLE` 列。
- `t_org` 是补出来的表，但不给 `t_user.org_id` 加外键——存量行会指向不存在的机构，
  存在性改由 `app/services/org.py::assert_org_exists` 在服务层守。
