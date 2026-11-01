"""知识库批量入库脚本：扫描目录里的文档，逐份分块 → 向量化 → 写入 Chroma。

用法：
  uv run python scripts/kb_ingest.py                       # 扫 ./data 下全部 pdf/md/txt
  uv run python scripts/kb_ingest.py --dir "D:\\文档" --recursive
  uv run python scripts/kb_ingest.py --file "C:\\x\\设计文档.pdf" --dry-run

前置条件：ollama serve 且 ollama pull bge-m3；MySQL 可用并已 alembic upgrade head。

脚本只负责"找文件"和"起事务"，入库本身调 KbService.ingest ——
与 HTTP 接口共用同一条链路（同一套清洗口径、同一个维度校验、同一张台账），
避免出现第二套入库逻辑后各自漂移。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import BASE_DIR, get_settings
from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.exceptions import AppError
from app.schemas.kb import KbIngestIn
from app.services.kb import KbService
from app.services.kb_chunking import SUPPORTED_SUFFIXES


def _collect_files(target_dir: Path, *, recursive: bool) -> list[Path]:
    """按支持的扩展名收集待入库文件，路径全部转成绝对路径。

    ingest 只接受绝对路径（这是"读服务器上已存在的文件"的能力，不做拼接），
    相对路径在这里就 resolves 掉，别让调用方去猜 cwd。
    """
    walker = target_dir.rglob("*") if recursive else target_dir.glob("*")
    return sorted(
        (path for path in walker if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES),
        key=lambda item: str(item).lower(),
    )


async def _ingest_one(path: Path) -> tuple[int, int]:
    """单文件入库，返回 (分块数, 耗时毫秒)。一个文件一个事务，失败不牵连其余。"""
    async with get_session_factory()() as session:
        uow = UnitOfWork(session)
        service = KbService(uow)
        result = await service.ingest(KbIngestIn(source_path=str(path)))
        await uow.commit()
        return result.chunk_count, result.elapsed_ms


async def main() -> int:
    parser = argparse.ArgumentParser(description="知识库批量入库")
    parser.add_argument(
        "--dir",
        type=Path,
        default=BASE_DIR / "data",
        help=f"扫描目录（默认项目 data/，支持 {'/'.join(SUPPORTED_SUFFIXES)}）",
    )
    parser.add_argument("--file", type=Path, action="append", help="只入库指定文件，可重复传")
    parser.add_argument("--recursive", action="store_true", help="递归扫描子目录")
    parser.add_argument(
        "--dry-run", action="store_true", help="只列出将被入库的文件，不向量化、不写库"
    )
    args = parser.parse_args()

    settings = get_settings()
    # --file 用了 action="append"，拿到的始终是列表
    files = (
        [item.resolve() for item in args.file]
        if args.file
        else _collect_files(args.dir.resolve(), recursive=args.recursive)
    )
    if not files:
        print(f"目录 {args.dir} 下没有找到可入库的文档（{'/'.join(SUPPORTED_SUFFIXES)}）")
        return 1

    print(
        f"待入库 {len(files)} 个文件，"
        f"Embedding={settings.embedding_model}@{settings.ollama_base_url}"
    )
    for path in files:
        print(f"  - {path}")
    if args.dry_run:
        return 0

    await init_engine()
    ok = failed = 0
    try:
        for path in files:
            try:
                chunks, elapsed = await _ingest_one(path)
            except AppError as exc:
                # 业务/依赖异常都只记录不中断：一批文档里一份扫描件版 PDF
                # 不该让前面已经灌好的成果一起丢掉。
                failed += 1
                print(f"[失败] {path.name}：{exc.message}", file=sys.stderr)
                continue
            ok += 1
            print(f"[完成] {path.name}：{chunks} 块，{elapsed} ms")
    finally:
        await dispose_engine()

    print(
        f"入库结束：成功 {ok}，失败 {failed}（失败详情见 GET /api/v1/kb/documents?status=failed）"
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
