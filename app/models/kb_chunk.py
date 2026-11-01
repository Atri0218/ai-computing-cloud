"""知识库分块模型 -> t_kb_chunk。

存的是"这篇被切成了哪几块、每块原文是什么"，即切块结果的人读台账。
Chroma 仍然是向量与检索的唯一入口，本表不参与召回：它服务三件 Chroma 干不了的事——
按文档翻页核对切块质量、把出处稳定地引用进评估记录、以及在向量库被重建前后比对差异。

正文两处都存是有意的冗余，不是第二份真相：切法由同一份 chunk_document() 产出，
写入与向量在同一篇文档的同一个流程里完成，而预览接口会把本表行数与向量条数一起回显，
真漂移了看得见（stats 面板的 chunk/vector 两个数不相等）。

chunk_index 从 0 起连续，与向量库里的 ``doc{document_id}c{index}`` 严格对应，
所以人工核对时可以拿着页码/小节直接回到原文，也能在向量库里定位同一条。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class KbChunk(Base, TimestampMixin):
    """一篇文档的一个原文分块。"""

    __tablename__ = "t_kb_chunk"
    __table_args__ = (
        # 同一篇里序号不重复：重灌走"整篇替换"，这个约束保证替换中途失败不会留下半新半旧
        UniqueConstraint("document_id", "chunk_index", name="uq_kb_chunk_doc_index"),
        {"comment": "知识库分块正文表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_kb_document.id", ondelete="CASCADE"),
        nullable=False,
        comment="所属文档 ID",
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, comment="分块序号，从 0 起")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="分块原文")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, comment="原文字符数")
    page_no: Mapped[int | None] = mapped_column(Integer, comment="PDF 页码，非 PDF 为空")
    section_title: Mapped[str | None] = mapped_column(
        String(512), comment="所属小节标题，用于人工回溯出处"
    )
