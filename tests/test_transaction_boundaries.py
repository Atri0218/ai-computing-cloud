"""事务边界守卫：任何写方法都必须自己划定提交点（不依赖请求级收尾提交）。

为什么需要这条守卫：``get_uow`` 在 ``yield`` 之后才 ``commit``，而 FastAPI 会把依赖的
收尾放在**响应已经交付给客户端之后**执行。只靠那次提交，服务代码就分不清
"我改完了"和"改动别人能看见了吗"这两件事：
- ``compute_job.submit`` 在响应期间还握着资源池的 ``FOR UPDATE`` 行锁，锁的持有时长
  被响应的序列化时间白白拖长；
- ``kb`` 入库在事务里调 Ollama 算向量，一次几十秒，事务横跨整个网络调用；
- 收尾提交如果失败（连接被 MySQL ``wait_timeout`` 掐断等），客户端早已拿到 200，
  写入却丢了 —— 响应码和事实不一致。

所以约定与 ``DeviceService.update_device`` 一致：改完就 ``await self._uow.commit()``，
再构造出参（``expire_on_commit=False`` 保证提交后对象仍可读）。请求级提交留着只做
只读请求与多步编排的兜底。

本测试不连数据库：它直接读服务源码，用 AST 找出"会写库的方法"并逐个检查提交点。
写库动作既包括仓储的 add/delete/flush 与 ``setattr(``，也包括 ``job.status = ...``
这类直接给 ORM 对象属性赋值的写法（后者用字符串标记扫不到，早期版本正因为如此漏掉了
``update_status``、``handle``、``logout`` 等 6 个方法）。
脏读窗口依赖时序、难以稳定复现（实测 JSON 接口 70 轮写完立刻读 0 次落空），
但"谁在握锁""谁把网络调用包在事务里"这类问题是结构性的，可以用结构断言钉住。
"""

from __future__ import annotations

import ast
import pathlib

SERVICES_DIR = pathlib.Path(__file__).resolve().parent.parent / "app" / "services"

# 写库动作的判定标记：仓储的增删、显式 flush，以及直接改 ORM 对象属性的更新
WRITE_MARKERS = (".add(", ".delete(", ".flush(", "setattr(")
COMMIT_MARKER = "_uow.commit()"

# 明确允许的例外：目前只有一条，且必须写清"谁来提交"。将来若真有"必须让调用方划定
# 提交点"的内部方法，在这里加一行"文件名::方法名"并附理由，而不是把整条守卫关掉。
ALLOW_NO_COMMIT: frozenset[str] = frozenset(
    {
        # 私有辅助：只改资源池占用，提交点由调用方 update_status / _settle_if_expired 划定
        "compute_job.py::_release",
        # 私有辅助：纯 clamp 计算，不碰数据库，由上面两个方法在锁内调用后统一提交
        "compute_job.py::_apply_release",
        # 任务提交的预付原语：与任务落库同事务，由 ComputeJobService.submit 统一提交。
        # 自己提交就等于"钱扣了、任务因为算力不足回滚"，方向必须是一起成或一起不成
        "wallet.py::prepay_job_order",
        # 终态退差额原语：与状态流转、算力释放同事务，由 ComputeJobService.update_status 提交
        "wallet.py::refund_unused_balance",
        # 摘掉一篇文档在三处的痕迹（向量、分块正文、台账行）。提交点必须留给调用方：
        # 覆盖分支里它紧跟"新内容已完整落库"，自己提交就会出现"旧的没了、新的还没提交"
        # 的中间态；delete_document 也是同样的道理，它提交前还要先回收上传副本。
        "kb.py::_purge",
    }
)


def _plain_attr_writes(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[int]:
    """找出"直接给某个局部对象的属性赋值"的语句行号。

    只靠 ``setattr(`` 这类字符串标记会漏掉 ``job.status = ...``、``pool.used_gpu += n``
    这种最常见的 ORM 更新写法——属性名改了、写法换了，守卫就瞎了。这里按 AST 判定：
    目标是属性、且属性链根不是 ``self``/``cls``（后者是给服务自身挂字段，不写库）。
    """
    lines: list[int] = []
    for sub in ast.walk(node):
        targets: list[ast.expr] = []
        if isinstance(sub, ast.Assign):
            targets = list(sub.targets)
        elif isinstance(sub, ast.AugAssign):
            targets = [sub.target]
        for target in targets:
            if not isinstance(target, ast.Attribute):
                continue
            root = target
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id not in {"self", "cls"}:
                lines.append(sub.lineno)
    return lines


def _write_methods() -> list[tuple[str, str, int, bool]]:
    """返回 (文件名, 方法名, 行号, 是否有提交点)。"""
    found: list[tuple[str, str, int, bool]] = []
    for path in sorted(SERVICES_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            body = ast.get_source_segment(source, node) or ""
            if not any(marker in body for marker in WRITE_MARKERS) and not _plain_attr_writes(node):
                continue
            found.append((path.name, node.name, node.lineno, COMMIT_MARKER in body))
    return found


def test_write_method_scan_is_not_empty() -> None:
    """先证明扫描本身是有效的：找到写方法才谈得上守卫，否则本文件会假绿。"""
    methods = _write_methods()
    assert len(methods) >= 26, f"只识别到 {len(methods)} 个写方法，标记规则可能失效：{methods}"


def test_every_service_write_path_commits_itself() -> None:
    missing = [
        f"app/services/{name}:{line}  {method}()"
        for name, method, line, has_commit in _write_methods()
        if not has_commit and f"{name}::{method}" not in ALLOW_NO_COMMIT
    ]
    assert not missing, (
        "以下写方法没有自己的提交点，会把事务一直开到请求收尾（响应之后）：\n  "
        + "\n  ".join(missing)
        + "\n请在写完后加 await self._uow.commit()，再构造出参。"
    )
