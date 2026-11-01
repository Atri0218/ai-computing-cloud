"""知识库文档台账模型 -> t_kb_document。

这一行只回答"这篇文档在不在、入到第几步、成了多少块、为什么失败"。
分块正文自 2026-10-30 起另存 t_kb_chunk（人读的切片台账），向量本体仍只在 Chroma：
文本存两处可以接受（切法由同一份代码产出，且比对本身就是"索引与台账有没有漂移"的体检项），
向量存两处才是真错误——MySQL 里的 float 数组既不能检索又要跟着重灌走。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

# 状态机取值见 app/schemas/kb.py 的 KbDocStatus：pending -> processing -> ready，
# 任一步异常 -> failed。单列 processing 是为了让"正在向量化"与"排队中"可区分——
# 大文件入库是分钟级操作，前端需要知道它是卡住了还是在跑。


class KbDocument(Base, TimestampMixin):
    """一篇已登记进知识库的源文档。"""

    __tablename__ = "t_kb_document"
    __table_args__ = (
        Index("idx_kb_document_status", "status"),
        # 查重按内容命中：同一份资料换个文件名或换个目录再传，路径键是拦不住的
        Index("idx_kb_document_source_hash", "source_hash"),
        # 同一文件重复入库走覆盖而不是新增行：路径就是它的自然键
        UniqueConstraint("source_path", name="uq_kb_document_source"),
        {"comment": "知识库文档台账表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, comment="展示名")
    source_path: Mapped[str] = mapped_column(String(512), nullable=False, comment="源文件绝对路径")
    # 可空：加列之前的存量行只能由回填脚本按磁盘上的原件补算，文件已经不在了的就永久留空，
    # 空值不参与查重（没有"未知哈希等于同一内容"这种推理）
    source_hash: Mapped[str | None] = mapped_column(
        String(64), comment="源文件字节的 sha256（十六进制小写），用于内容级查重"
    )
    file_type: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="类型: pdf/markdown/text"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        comment="状态: pending 待入库/processing 向量化中/ready 已入库/failed 失败",
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="有效分块数"
    )
    char_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="清洗后正文字数"
    )
    embed_model: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="向量化模型，如 bge-m3"
    )
    embed_dim: Mapped[int] = mapped_column(Integer, nullable=False, comment="向量维度")
    error_message: Mapped[str | None] = mapped_column(
        String(512), comment="失败原因，成功入库后清空"
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="SET NULL"), comment="登记人 ID"
    )
