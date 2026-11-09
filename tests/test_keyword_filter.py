"""列表接口关键字过滤的守卫测试（不连数据库）。

放在提交前跑而不是靠页面点出来：字段拼错、忘转义通配符、router 漏挂参数，
三类问题在 SQL 层面就能判定。真库命中/未命中在 tests/test_mandatory_items.py 里跑。
"""

from __future__ import annotations

# 只为触发 app.repositories.* 的导入：__subclasses__ 认得出谁，取决于谁被导入了
import app.db.uow  # noqa: F401
import pytest
from app.main import create_app
from app.repositories.alert import AlertRepository
from app.repositories.base import BaseRepository
from app.repositories.compute_job import ComputeJobRepository
from app.repositories.device import DeviceRepository
from app.repositories.service_plan import ServicePlanRepository
from app.repositories.user import UserRepository
from sqlalchemy.dialects import mysql

LIST_ROUTES = (
    "/api/v1/devices",
    "/api/v1/pools",
    "/api/v1/jobs",
    "/api/v1/jobs/queue",
    "/api/v1/alerts",
    "/api/v1/alert-reports",
    "/api/v1/billing/orders",
    "/api/v1/billing/statements",
    "/api/v1/kb/documents",
    "/api/v1/kb/eval/cases",
    "/api/v1/orgs",
    "/api/v1/users",
)

# 允许被关键字搜到的仓储。新增一张可搜的表要在这里显式认领：
# 读接口放宽容易，事后没人记得哪张表的哪些列已经对外可模糊查询。
SEARCHABLE_REPOS = {
    "AlertRepository",
    "AlertReportRepository",
    "BillingOrderRepository",
    "ComputeJobRepository",
    "DeviceRepository",
    "KbDocumentRepository",
    "KbEvalCaseRepository",
    "OrgRepository",
    "ResourcePoolRepository",
    "UserAuditLogRepository",
    "UserRepository",
}


def _repo_classes() -> set[type[BaseRepository]]:
    """递归收集 BaseRepository 的全部子类，新增仓储自动纳入检查。"""
    found: set[type[BaseRepository]] = set()
    stack: list[type[BaseRepository]] = [BaseRepository]
    while stack:
        for sub in stack.pop().__subclasses__():
            found.add(sub)
            stack.append(sub)
    return found


def _like_params(repo: BaseRepository, keyword: str) -> set[str]:
    """keyword 真正绑定进 SQL 的 LIKE 模式串（不含两侧由数据库补上的通配符）。"""
    clause = repo._keyword_clause(keyword)
    assert clause is not None
    compiled = clause.compile(dialect=mysql.dialect())
    return {str(value) for value in compiled.params.values()}


def _sql(repo: BaseRepository, keyword: str) -> str:
    clause = repo._keyword_clause(keyword)
    assert clause is not None
    return str(clause.compile(dialect=mysql.dialect()))


def test_keyword_fields_are_real_columns() -> None:
    """声明的可搜列必须真实存在：拼错一个字段名，线上就是一个 500。"""
    for repo in _repo_classes():
        for field in repo.keyword_fields:
            assert hasattr(repo.model, field), f"{repo.__name__} 搜幽灵列 {field}"


def test_searchable_repos_are_deliberate() -> None:
    """可搜仓储清单固定，防止顺手把不该对外模糊查询的表放开。"""
    assert {r.__name__ for r in _repo_classes() if r.keyword_fields} == SEARCHABLE_REPOS


def test_password_hash_is_never_searchable() -> None:
    """口令哈希绝不进 LIKE：能模糊匹配哈希片段，就等于把密钥当检索字段。"""
    assert "password_hash" not in UserRepository.keyword_fields


@pytest.mark.parametrize("route", LIST_ROUTES)
def test_list_route_declares_optional_keyword(route: str) -> None:
    """router 漏挂 KeywordDep 时前端的搜索框会静默失灵，所以直接对 OpenAPI 断言。"""
    params = {p["name"]: p for p in create_app().openapi()["paths"][route]["get"]["parameters"]}
    assert "keyword" in params, f"{route} 没有暴露 keyword 查询参数"
    assert params["keyword"]["in"] == "query", f"{route} 的 keyword 不在 query 上"
    assert params["keyword"]["required"] is False, f"{route} 的 keyword 成了必填"


@pytest.mark.parametrize("route", LIST_ROUTES)
def test_keyword_length_is_capped(route: str) -> None:
    """上限 64：前置通配 LIKE 走不了索引，更长的串只拖慢查询，不会搜得更准。"""
    spec = create_app().openapi()
    keyword = next(p for p in spec["paths"][route]["get"]["parameters"] if p["name"] == "keyword")
    variants = keyword["schema"].get("anyOf", [keyword["schema"]])
    strings = [s for s in variants if s["type"] == "string"]
    assert [s.get("maxLength") for s in strings] == [64], f"{route} 的 keyword 缺 maxLength=64"


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_keyword_adds_no_condition(blank: str | None) -> None:
    """空白等于没传：否则用户清空输入框会看到一张空表。"""
    assert DeviceRepository(None)._keyword_clause(blank) is None  # type: ignore[arg-type]


def test_wildcards_are_escaped() -> None:
    """一个 % 或 _ 不能把"筛过的列表"变回全表：SQLAlchemy 里 % 是通配符，必须转义。"""
    repo = DeviceRepository(None)  # type: ignore[arg-type]
    assert _like_params(repo, "%") == {"/%"}
    assert _like_params(repo, "_") == {"/_"}
    assert _like_params(repo, "a%b_c") == {"a/%b/_c"}
    assert "ESCAPE" in _sql(repo, "%"), "转义符没进 SQL，转义等于没做"


def test_keyword_ors_every_declared_column() -> None:
    """声明几列就命中几列：漏一列就是"明明搜得到却不在结果里"。"""
    sql = _sql(DeviceRepository(None), "GPU")  # type: ignore[arg-type]
    for column in DeviceRepository.keyword_fields:
        assert column in sql, f"关键字 SQL 少了 {column}"
    assert sql.count("LIKE") == len(DeviceRepository.keyword_fields)


def test_cross_table_keyword_uses_subquery() -> None:
    """告警只存 device_id，按设备编码搜要下推成子查询，而不是在 Service 里捞全表再筛。"""
    sql = _sql(AlertRepository(None), "GPU").upper()  # type: ignore[arg-type]
    assert "IN (SELECT" in sql and "T_DEVICE.DEVICE_CODE" in sql
    assert "JOIN" not in sql, "计数走 IN 而不是 JOIN，total 才不需要 distinct"


def test_job_keyword_covers_pool_and_customer_names() -> None:
    """任务表只有编号，运营搜的是池名和客户名，两张维表都要进 OR。"""
    sql = _sql(ComputeJobRepository(None), "GPU").upper()
    assert "T_RESOURCE_POOL" in sql and "T_USER" in sql


def test_repo_without_keyword_fields_fails_loudly() -> None:
    """未声明 keyword_fields 的仓储收到关键字必须报错：静默不过滤会让用户以为筛选生效了。"""
    with pytest.raises(AttributeError, match="ServicePlan"):
        ServicePlanRepository(None)._keyword_clause("GPU")


def test_misspelled_keyword_field_fails_loudly() -> None:
    """字段名拼错同样要报错，而不是悄悄少搜一列。"""

    class _Broken(DeviceRepository):
        keyword_fields = ("device_codem",)

    with pytest.raises(AttributeError, match="device_codem"):
        _Broken(None)._keyword_clause("GPU")
