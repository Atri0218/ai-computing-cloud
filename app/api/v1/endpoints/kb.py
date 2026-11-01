"""知识库（向量检索）接口。

第一阶段"文档入库"对外只有两类动作：
- manage：把文档灌进向量库 / 删掉（写操作，改的是索引）
- view：查台账、做语义检索（读操作）

写权限与读权限是两个依赖叠加而不是取并集，因此授予角色时必须让 manage ⊆ view，
否则一个只有 kb:manage 的角色会被 router 级的 kb:view 卡死。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile

from app.api.deps import (
    CurrentUser,
    KbEvalLedgerDep,
    KbServiceDep,
    KeywordDep,
    PaginationDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.exceptions import BusinessValidationError, ServiceUnavailableError
from app.schemas.common import Page
from app.schemas.kb import (
    KbAskIn,
    KbAskOut,
    KbChunksOut,
    KbConflictMode,
    KbDocStatus,
    KbDocumentOut,
    KbEvalCaseIn,
    KbEvalCaseOut,
    KbEvalCompareOut,
    KbEvalKind,
    KbEvalReviewIn,
    KbEvalRowOut,
    KbEvalRunBriefOut,
    KbEvalRunOut,
    KbEvalStartIn,
    KbIngestIn,
    KbIngestOut,
    KbSearchIn,
    KbSearchOut,
    KbStatsOut,
)
from app.tasks import kb_eval_runner

router = APIRouter(
    prefix="/kb",
    tags=["知识库检索"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("kb:view"))],
)
manage_only = Depends(require_permissions("kb:manage"))

# 上传体积上限：pypdf 是整篇读进内存再逐页解析的，
# 不设上限的话一个几百 MB 的扫描件就能把 worker 内存打满，拖垮同进程的所有请求。
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
# 分块读粒度：只比上限多留一个块的余量，读满 32MB 就断，不必为一次误传付几百 MB 内存
_UPLOAD_READ_BYTES = 1024 * 1024


@router.get("/stats", response_model=KbStatsOut, summary="知识库状态")
async def stats(service: KbServiceDep) -> KbStatsOut:
    return await service.stats()


@router.get("/documents", response_model=Page[KbDocumentOut], summary="文档台账列表")
async def list_documents(
    pagination: PaginationDep,
    service: KbServiceDep,
    status: KbDocStatus | None = Query(
        default=None, description="状态过滤: pending/processing/ready/failed"
    ),
    keyword: KeywordDep = None,
) -> Page[KbDocumentOut]:
    return await service.list_documents(pagination, status=status, keyword=keyword)


@router.get("/documents/{document_id}", response_model=KbDocumentOut, summary="文档台账详情")
async def get_document(document_id: int, service: KbServiceDep) -> KbDocumentOut:
    return await service.get_document(document_id)


@router.get(
    "/documents/{document_id}/chunks",
    response_model=KbChunksOut,
    summary="预览文档的原文分块",
)
async def list_document_chunks(document_id: int, service: KbServiceDep) -> KbChunksOut:
    """读出这篇到底被切成了哪几块（t_kb_chunk 正文），并带上向量库的条数用于对账。

    挂 kb:view 而不是 kb:manage：调度员也需要能核对"资料里到底有没有这句话"，
    才能判断助手答错是检索的问题还是语料的问题。语料本身是平台自述文档，
    不含客户数据，所以给出原文不构成越权面。
    """
    return await service.list_chunks(document_id)


@router.post(
    "/documents",
    response_model=KbIngestOut,
    status_code=201,
    summary="按服务器路径入库文档",
    dependencies=[manage_only],
)
async def ingest_document(
    payload: KbIngestIn, service: KbServiceDep, user: CurrentUser
) -> KbIngestOut:
    return await service.ingest(payload, user_id=user.id)


@router.post(
    "/documents/upload",
    response_model=KbIngestOut,
    status_code=201,
    summary="上传文档并入库",
    dependencies=[manage_only],
)
async def upload_document(
    service: KbServiceDep,
    user: CurrentUser,
    file: UploadFile = File(description="待入库文档: pdf/md/markdown/txt"),
    on_conflict: KbConflictMode = Form(
        default="error",
        description="内容与库里另一篇相同时：error 拒绝 / skip 沿用旧的 / overwrite 覆盖旧的",
    ),
) -> KbIngestOut:
    content = await _read_limited(file, MAX_UPLOAD_BYTES)
    return await service.ingest_upload(
        filename=file.filename or "untitled",
        content=content,
        user_id=user.id,
        on_conflict=on_conflict,
    )


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    """边读边比长度，超限就断，而不是先整篇读进内存再判。

    ``await file.read()`` 无参读的是全部内容：把上限写在读之后，等于把
    "32MB 上限"实际生效的位置定在内存已经涨到几百 MB 之后 —— 一个误传的扫描件
    就能打死 worker，而同进程里正在跑的检索会跟着一起排队。
    """
    buffer = bytearray()
    while True:
        piece = await file.read(_UPLOAD_READ_BYTES)
        if not piece:
            break
        buffer += piece
        if len(buffer) > limit:
            raise BusinessValidationError(
                f"文件超过 {limit // 1024 // 1024}MB 上限，请先在服务器上准备好再按路径入库"
            )
    return bytes(buffer)


@router.delete("/documents/{document_id}", summary="删除文档及其向量", dependencies=[manage_only])
async def delete_document(document_id: int, service: KbServiceDep) -> dict[str, object]:
    """台账与向量必须一起消失，否则已删除文档的内容仍会被检索命中。"""
    return await service.delete_document(document_id)


@router.post(
    "/documents/{document_id}/reprocess",
    response_model=KbIngestOut,
    summary="按台账原路径重新入库",
    dependencies=[manage_only],
)
async def reprocess_document(document_id: int, service: KbServiceDep) -> KbIngestOut:
    """改了分块口径（``CHUNK_*``）或语料正文之后，用台账里的路径把这篇重灌一遍。

    向量库里的存量不会跟着配置变，预览页的"过大分块"就是在报这批旧切法。
    出参与 ``POST /documents`` 完全一致，前端复用同一句成功提示即可。
    """
    return await service.reprocess_document(document_id)


@router.post("/search", response_model=KbSearchOut, summary="语义检索")
async def search(payload: KbSearchIn, service: KbServiceDep) -> KbSearchOut:
    """用自然语言问题召回最相关的若干原文片段（带页码与章节出处）。"""
    return await service.search(payload)


@router.post("/ask", response_model=KbAskOut, summary="知识库问答（检索 + 生成）")
async def ask(payload: KbAskIn, service: KbServiceDep) -> KbAskOut:
    """召回原文片段后交给 qwen-plus 生成答案，答案中的 [编号] 对应 references 里的出处。

    与 /search 同为 kb:view：只读，不改索引。生成端按 token 计费且不重试，
    失败会原样返回 503，由调用方决定是否再问一次。
    """
    return await service.ask(payload)


# ------------------------------ 评估跑批 ------------------------------
# 为什么不是同步接口：10 题带生成要 40–70 秒，而前端的 axios 超时是 20 秒。
# 把跑批塞进一次请求，只能全局放大超时（所有 kb 接口一起失去保护）或让前端必挂，
# 所以这里起任务返 202，再由 GET /kb/evaluate/{run_id} 轮询整份快照。
# 快照读的是 t_kb_eval_run 与它的逐题表：进度每题写一次库，重启后历史仍在。


@router.post(
    "/evaluate",
    response_model=KbEvalRunOut,
    status_code=202,
    summary="发起知识库评估跑批",
    dependencies=[manage_only],
)
async def start_evaluation(
    payload: KbEvalStartIn, ledger: KbEvalLedgerDep, service: KbServiceDep, user: CurrentUser
) -> KbEvalRunOut:
    """登记一次跑批并立刻返回当时的行（``status=running``），执行交给后台任务。

    发起前先查一次生成端是否配好密钥：任务已经登记、跑到第一题才报"没有密钥"，
    页面会先转十几秒再失败，那段时间里没人知道它其实根本不可能成功。
    """
    if not payload.retrieval_only:
        stats = await service.stats()
        if not stats.llm_ready:
            raise ServiceUnavailableError(
                "未配置 DASHSCOPE_API_KEY，生成端不可用；"
                "可以先用「只测召回」跑一遍，那条路径不需要密钥也不花 token"
            )
    run_no, _ = await kb_eval_runner.start(
        ledger,
        k=payload.k,
        k_sweep=payload.k_sweep,
        generate=not payload.retrieval_only,
        write_file=payload.write_file,
        user_id=user.id,
    )
    return await ledger.run_detail(run_no)


@router.get("/evaluate", response_model=list[KbEvalRunBriefOut], summary="最近评估记录")
async def list_evaluations(
    ledger: KbEvalLedgerDep,
    limit: int = Query(default=10, ge=1, le=50, description="返回最近几条"),
) -> list[KbEvalRunBriefOut]:
    """历次跑批的头部与指标。逐题正文不在这里，列表接口不拖全文。"""
    return await ledger.list_runs(limit)


@router.get("/evaluate/{run_id}", response_model=KbEvalRunOut, summary="评估进度与逐题结果")
async def get_evaluation(run_id: str, ledger: KbEvalLedgerDep) -> KbEvalRunOut:
    """整份快照：进度用 done/total 与 current，跑完之后 rows、summary 与 report 一起给。"""
    return await ledger.run_detail(run_id)


# ------------------------------ 评估用例与人工评价 ------------------------------
# 用例是"活的"那一半：题面、关键词、复核要点都能在页面上改，改完只对之后的跑批生效。
# 读它要 kb:view（调度员也要能看本轮到底考了什么题），写它要 kb:manage，与文档入库同口径。


@router.get("/eval/cases", response_model=list[KbEvalCaseOut], summary="评估用例列表")
async def list_eval_cases(
    ledger: KbEvalLedgerDep,
    kind: KbEvalKind | None = Query(default=None, description="题型过滤"),
    keyword: KeywordDep = None,
) -> list[KbEvalCaseOut]:
    """按建号顺序返回用例，跑批就是按这个顺序出题的。"""
    return await ledger.list_cases(kind=kind, keyword=keyword)


@router.post(
    "/eval/cases",
    response_model=KbEvalCaseOut,
    status_code=201,
    summary="新增评估用例",
    dependencies=[manage_only],
)
async def create_eval_case(payload: KbEvalCaseIn, ledger: KbEvalLedgerDep) -> KbEvalCaseOut:
    return await ledger.create_case(payload)


@router.put(
    "/eval/cases/{case_id}",
    response_model=KbEvalCaseOut,
    summary="修改评估用例",
    dependencies=[manage_only],
)
async def update_eval_case(
    case_id: int, payload: KbEvalCaseIn, ledger: KbEvalLedgerDep
) -> KbEvalCaseOut:
    """整体替换一道题。题号不可改，改了会被 10002 拒绝并说明原因。"""
    return await ledger.update_case(case_id, payload)


@router.delete(
    "/eval/cases/{case_id}",
    summary="删除评估用例",
    dependencies=[manage_only],
)
async def delete_eval_case(case_id: int, ledger: KbEvalLedgerDep) -> dict[str, object]:
    """只删用例本身。已经跑完的那些行是历史，不会因为删题而消失。"""
    return await ledger.delete_case(case_id)


@router.put(
    "/eval/items/{item_id}/review",
    response_model=KbEvalRowOut,
    summary="回填一道题的人工评价",
    dependencies=[manage_only],
)
async def review_eval_item(
    item_id: int, payload: KbEvalReviewIn, ledger: KbEvalLedgerDep, user: CurrentUser
) -> KbEvalRowOut:
    """把"回答到底有没有依据"写进逐题行，并用同一套函数重算那一次的指标与报表。

    这一栏在报表里原本是"待人工填写"，机器判不了：命中判定只看召回片段是否含关键词，
    它不知道答案是不是真的照着片段说的。评价 ``review_ok=null`` 表示撤销评价、退回待评。
    """
    return await ledger.review_item(item_id, payload, user_id=user.id)


@router.get("/eval/compare", response_model=KbEvalCompareOut, summary="两次评估运行对比")
async def compare_evaluations(
    ledger: KbEvalLedgerDep,
    left: str = Query(min_length=1, max_length=32, description="先跑的那次任务号"),
    right: str = Query(min_length=1, max_length=32, description="后跑的那次任务号"),
) -> KbEvalCompareOut:
    """按题号对齐两次运行，各自交出自己的快照。

    题干与关键词也在两侧各留一份：用例是可以改的，对比要看的就是"当时那道题"，
    把题干合成一列反而会把"改了问法之后命中率变了"这件事藏起来。
    """
    return await ledger.compare(left, right)
