"""应用配置中心（pydantic-settings）。

设计决策：
1. 单一 Settings + lru_cache 单例 —— 避免各模块重复读取环境变量导致行为不一致；
2. APP_ENV 决定加载 ``.env.{env}`` 覆盖层 —— dev/test/prod 三环境共用一份代码与默认值；
3. 数据库 DSN 由分散字段拼装 —— 便于在 K8s ConfigMap/Secret 中逐项注入，
   同时保留 DATABASE_URL 整体覆盖能力（云托管数据库常直接给一个 URL）。
"""

from __future__ import annotations

import logging
import os
import secrets
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]  # app/core/config.py -> 项目根
logger = logging.getLogger("app.core.config")


class Environment(StrEnum):
    """运行环境枚举，使用 StrEnum 保证与环境变量字符串直接可比。"""

    DEV = "dev"
    TEST = "test"
    PROD = "prod"


def _env_files() -> tuple[str, ...]:
    """返回按优先级从低到高的 env 文件列表（后者覆盖前者）。"""
    env = os.getenv("APP_ENV", Environment.DEV.value).lower()
    return (str(BASE_DIR / ".env"), str(BASE_DIR / f".env.{env}"))


class Settings(BaseSettings):
    """全局配置对象。字段名即环境变量名（不区分大小写）。"""

    model_config = SettingsConfigDict(
        env_file=_env_files(),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",  # 容忍环境里多余的无关变量，避免启动即崩
    )

    # ---------- 应用 ----------
    app_env: Environment = Environment.DEV
    app_name: str = "智算云·算力与数据中心运营管理平台"
    app_version: str = "0.1.0"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    # ---------- 数据库 ----------
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    db_user: str = "root"
    # 不给默认密码：缺失时启动即报错，胜过生产漏配环境变量时静默用上开发口令
    db_password: str = ""
    db_name: str = "ai_cloud"
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_echo: bool = False  # 仅 dev/test 打开，生产打开会拖垮性能并泄漏数据
    database_url: str | None = None  # 整体覆盖用，优先级最高

    # ---------- 安全 ----------
    # 不给默认密钥：默认值写在源码里，等于任何读过仓库的人都能伪造管理员 token。
    # 缺失/过弱的处理见 _guard_jwt_secret —— prod 直接拒绝启动，dev 换成进程内随机串。
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # ---------- 跨域 ----------
    cors_origins: list[str] = ["http://localhost:5173"]

    # ---------- 计费 / 能效口径 ----------
    # GPU 单价（元/卡时）：任务提交时用于给出预估费用，口径见设计文档 3.3.1 的示例
    gpu_unit_price: Decimal = Decimal("25")
    # 电网碳排放因子（kgCO2/kWh）：能效上报未带碳排时按 总能耗 × 该因子 推导
    carbon_emission_factor_kg_per_kwh: Decimal = Decimal("0.5568")
    # 单客户并行任务上限：防止个别客户挤占全部算力
    max_running_jobs_per_customer: int = 50
    # 任务运行时长上限的默认值（分钟）：客户既没填时长也没填预估时使用。
    # t_compute_job.time_limit_minutes 的列默认值必须和它一致，由测试钉住。
    job_default_time_limit_minutes: int = Field(default=60, ge=1)
    # 内置调度器：提交即起调 + 周期扫描到期结单。多 worker 部署想只让一个进程扫描时，
    # 可以关掉它并改用 POST /jobs/scheduler/run 由运维/定时任务触发。
    auto_schedule: bool = True
    scheduler_tick_seconds: int = Field(default=5, ge=1, le=3600)

    # ---------- 知识库 / 向量检索 ----------
    # Embedding 统一走本地 Ollama 的 OpenAI 兼容端点（{base}/v1/embeddings）。
    # 本地服务不校验口令，但 OpenAI 协议要求 Authorization 非空，所以 key 用占位值 "ollama"。
    ollama_base_url: str = "http://localhost:11434"
    embedding_api_key: str = "ollama"
    embedding_model: str = "bge-m3"
    # bge-m3 输出 1024 维。入库时逐条校验维度：换模型会导致新旧向量不可比，
    # 混在同一个集合里检索结果会静默错乱，必须在写库前拦住。
    embedding_dim: int = 1024
    embedding_batch_size: int = 32
    embedding_timeout_seconds: int = 60
    # Chroma 为嵌入式（PersistentClient）部署，索引落在本地磁盘，不额外起服务。
    # 相对路径一律按项目根解析（见 chroma_path），避免从不同 cwd 启动时写出第二个库。
    chroma_db_path: str = "./chroma_db"
    chroma_collection: str = "acc_knowledge_base"
    kb_upload_dir: str = "data/uploads"
    # 分块口径：目标 400 字、允许区间 200–500 字、相邻块重叠 80 字。
    # 上限从 1000 压到 500：一块越大，多个主题的向量被平均得越狠，命中后塞进
    # prompt 的无关内容也越多，500 字基本能保证"一块一个主题"。重叠是为了避免
    # 关键句正好被切断后两不靠；超上限仍会硬切兜底，防止无标点长段撑爆向量。
    chunk_size: int = 400
    chunk_min_size: int = 200
    chunk_max_size: int = 500
    chunk_overlap: int = 80
    kb_top_k: int = 5
    kb_max_top_k: int = 20
    # RAG 检索策略：vector 仅向量、keyword 仅 BM25、hybrid 使用 RRF 融合两路排名。
    kb_retrieval_mode: str = "hybrid"
    kb_vector_candidates: int = Field(default=20, ge=1, le=100)
    kb_keyword_candidates: int = Field(default=20, ge=1, le=100)
    kb_rrf_k: int = Field(default=60, ge=1, le=1000)

    # ---------- 大模型生成（阿里云百炼，OpenAI 兼容 /chat/completions）----------
    # 密钥只从 .env 读，不给默认值：缺失时 ask() 直接 503 报"未配置密钥"，
    # 胜过把空串发往远端换回一句含义不明的 401。
    dashscope_api_key: str = ""
    dashscope_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen3.8-flash"
    # 问答场景要的是可复现的归纳，不是创造性：温度固定 0
    llm_temperature: float = 0.0
    llm_timeout_seconds: int = 120
    llm_max_tokens: int = 1200

    # ---------- 对话助手（历史会话）----------
    # 记忆窗口的 token 预算：只约束【历史对话】，不含 system 提示词与本轮检索资料。
    # 按整轮丢弃，超出的早期轮次不送模型但仍完整保存在库里。
    chat_memory_token_limit: int = 3000

    # ---------- Agent 执行边界 ----------
    # 这是全项目统一的工具预算。ReAct 循环、LangGraph 执行器和 Router Skill 都使用同一个
    # RunBudget，不能各自实现一个计数器：否则某个分支就会绕过“最多 5 次”的验收要求。
    agent_max_tool_calls: int = Field(default=5, ge=1, le=20)
    agent_max_replans: int = Field(default=1, ge=0, le=3)
    agent_tool_timeout_seconds: int = Field(default=30, ge=1, le=180)
    agent_run_timeout_seconds: int = Field(default=180, ge=10, le=900)
    # 课程演示模式：没有真实任务-设备绑定或监控数据时，允许工具生成明确标注的模拟
    # 分诊诊断，供管理员在确认前审阅。生产环境应保持 false，禁止伪造设备归因。
    agent_triage_demo_mode: bool = False

    # ---------- MCP 业务工具服务 ----------
    # Agent 是 MCP Client，业务查询工具由独立 MCP Server 暴露。URL 留在配置里而不是提示词，
    # 模型无法把请求导向任意地址，避免 SSRF。
    mcp_url: str = "http://127.0.0.1:8010/mcp"
    mcp_shared_key: str = ""
    mcp_server_host: str = "127.0.0.1"
    mcp_server_port: int = 8010
    mcp_backend_base_url: str = "http://127.0.0.1:8000/api/v1"

    # ---------- Dify 工作流 ----------
    # 地址和 Workflow ID 都由服务端固定；模型只生成业务输入，不生成 URL。
    dify_base_url: str = ""
    dify_api_key: str = ""
    dify_report_workflow_key: str = ""
    dify_timeout_seconds: int = Field(default=60, ge=1, le=300)

    # ---------- LangSmith Trace ----------
    langsmith_tracing: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "ai-computing-cloud-agents"
    langsmith_endpoint: str = "https://api.smith.langchain.com"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def chroma_path(self) -> str:
        """Chroma 持久化目录的绝对路径（相对项目根，便于整机搬迁）。

        只交给 pathlib 归一化：`BASE_DIR / "./x"` 会自然得到 BASE_DIR/x，
        而传入绝对路径时右侧覆盖左侧。别用 lstrip 去点号，那会把
        ".hidden" 这类目录名的前导点一起吃掉。
        """
        return str(BASE_DIR / self.chroma_db_path)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def kb_upload_path(self) -> str:
        """上传文档的落盘目录绝对路径。"""
        return str(BASE_DIR / self.kb_upload_dir)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sqlalchemy_database_uri(self) -> str:
        """异步 DSN。

        用户名/密码/库名全部做百分比编码：库名含空格或中文时，
        不编码会被 SQLAlchemy 当成非法 URL 直接报错。
        scheme 用 mysql+aiomysql；如需回到 PostgreSQL，把 DATABASE_URL 覆盖即可。
        """
        if self.database_url:
            return self.database_url
        user = quote(self.db_user, safe="")
        password = quote(self.db_password, safe="")
        db_name = quote(self.db_name, safe="")
        return f"mysql+aiomysql://{user}:{password}@{self.db_host}:{self.db_port}/{db_name}"

    @property
    def is_prod(self) -> bool:
        """生产环境判断：用于关闭 docs、收敛错误信息等。"""
        return self.app_env == Environment.PROD


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """配置单例。测试中用 ``get_settings.cache_clear()`` 重置。"""
    cfg = Settings()
    _guard_jwt_secret(cfg)
    return cfg


# 仓库里出现过的占位串：它们一旦被当真密钥用，鉴权就等同于关闭了
_PLACEHOLDER_JWT_SECRETS = frozenset(
    {"please-change-this-secret-in-prod", "change-me", "changeme", "secret", "jwt-secret"}
)
# HS256 的推荐强度是 256 位；短于此的串多半是人手写的口令，可被离线爆破
_MIN_SECRET_CHARS = 32


def _guard_jwt_secret(cfg: Settings) -> None:
    """保证签名密钥是自己生成的长随机串，绝不让公开的占位值去签 token。

    为什么 prod 要拒绝启动而不是告警：用默认密钥上线，系统的表现和正常运行
    完全一样——能登录、能鉴权、日志里没有异常，只有攻击者伪造出 admin token 时
    才会被发现。这类"静默失效"的配置错误必须挡在进程门口。

    为什么 dev/test 不阻断：课程项目要求 clone 下来就能跑。这里换成进程内
    随机串，既不落到公开占位值上，代价也只是一次重启后需要重新登录。
    """
    key = cfg.jwt_secret_key.strip()
    if key not in _PLACEHOLDER_JWT_SECRETS and len(key) >= _MIN_SECRET_CHARS:
        return
    if cfg.is_prod:
        raise RuntimeError(
            f"JWT_SECRET_KEY 不可用（占位值或长度 {len(key)} < {_MIN_SECRET_CHARS}）。"
            '生成密钥：python -c "import secrets; print(secrets.token_hex(32))"，'
            "写入 .env.prod（或部署平台的 Secret）后重新启动。"
        )
    cfg.jwt_secret_key = secrets.token_hex(32)
    # setup_logging 在 lifespan 里才装配，这里靠 logging 的兜底 handler 打到 stderr
    logger.warning(
        "JWT_SECRET_KEY 未配置或过弱，本次进程改用随机临时密钥："
        "重启后所有 token 失效，多进程部署还会互相验不过。"
        "请在 .env.dev 里固化一个长度 >=32 的随机串。"
    )


settings: Settings = get_settings()
