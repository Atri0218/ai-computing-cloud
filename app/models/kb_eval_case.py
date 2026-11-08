"""知识库评估用例模型 -> t_kb_eval_case。

一道题在这一张表里是**活的**：可以改题干、改关键词、删掉重写。改完只对之后的跑批生效，
已经跑完的那些题各自带着当时的快照（见 t_kb_eval_run_item），历史不会因为改题而失真。

kind 的三种取值决定了这道题进哪个分母：uncovered（资料未覆盖）不计入命中率，
它考的是"库里没有的时候有没有老实说没有"。
"""

from __future__ import annotations

from sqlalchemy import JSON, BigInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class KbEvalCase(Base, TimestampMixin):
    """一道评估用例（题面 + 判定依据 + 复核要点）。"""

    __tablename__ = "t_kb_eval_case"
    __table_args__ = (
        # 题号是人和报表指代一道题用的名字，重复了就不知道说的是哪条
        UniqueConstraint("case_no", name="uq_kb_eval_case_no"),
        {"comment": "知识库评估用例表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    case_no: Mapped[str] = mapped_column(String(16), nullable=False, comment="题号，如 Q1")
    kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="direct",
        comment="题型: direct 直接回答/paraphrase 同义改写/uncovered 资料未覆盖",
    )
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="题干")
    expected_knowledge: Mapped[str | None] = mapped_column(
        String(512), comment="预期依据（资料里的小节标题或要点）"
    )
    # 命中判定的关键词列表。用 JSON 而不是逗号拼接：关键词本身可能含逗号（如"55%、92%"），
    # 拼接之后再拆会把一道题拆成两个判定条件
    expect_keywords: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, comment="命中判定关键词"
    )
    expect_mode: Mapped[str] = mapped_column(
        String(8), nullable=False, default="any", comment="关键词口径: any 任一/all 全部"
    )
    # 跨小节的多部分题：每个内层列表是一个分项的同义词，分项内任一命中即算该分项。
    # 空（None）表示单部分题，判定仍然只看 expect_keywords + expect_mode。
    # 用 JSON 而不是拆一张 t_kb_eval_case_part 表：分项从不单独查询，读一道题就必读它的全部分项
    expect_parts: Mapped[list[list[str]] | None] = mapped_column(
        JSON, comment="分项判定关键词，多部分题才有；每项内任一命中算该项"
    )
    review_note: Mapped[str | None] = mapped_column(String(512), comment="人工复核要点")
