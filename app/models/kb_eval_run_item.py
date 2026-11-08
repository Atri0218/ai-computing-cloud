"""知识库评估逐题结果模型 -> t_kb_eval_run_item。

一行 = 一次跑批里的一道题。这一行存的是**当时的快照**，不是用例的引用视图：
题干、预期依据、判定关键词都跟着抄一份，之后用例怎么改，这一行都不动。
没有这条规矩，"改了一个关键词让历史命中率变高"就会变成一个查不出来的 bug。

人工评价（review_*）落在这一行而不是用例上：人判的是"这一次这个回答有没有依据"，
同一道题下周重跑的答案是另一个文本，评价不能跨运行继承。
报表里原本写"待人工填写：＿＿"的那一栏，从这张表出数。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class KbEvalRunItem(Base, TimestampMixin):
    """一次跑批里一道题的完整结果。"""

    __tablename__ = "t_kb_eval_run_item"
    __table_args__ = (
        # 题号是一次跑批内指代一道题的名字：两次插入同一个 Q3，对比接口就不知道在说哪条
        UniqueConstraint("run_id", "case_no", name="uq_kb_eval_run_item_case"),
        {"comment": "知识库评估逐题结果表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_kb_eval_run.id", ondelete="CASCADE"),
        nullable=False,
        comment="所属跑批 ID",
    )
    # 连接用例与结果的键是 case_no（唯一且不可改），这里刻意不设 case_id 外键：
    # 外键会让"跑批正跑到 Q3 时管理员删掉 Q3"变成一次插入失败，整轮跑批跟着报错；
    # 而题号本来就抄了一份，用例删了历史记录照样说得出自己考的是哪道题。
    case_no: Mapped[str] = mapped_column(String(16), nullable=False, comment="题号快照")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, comment="题型快照")
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="题干快照")
    expected_knowledge: Mapped[str | None] = mapped_column(String(512), comment="预期依据快照")
    expect_keywords: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, comment="命中判定关键词快照"
    )
    expect_mode: Mapped[str] = mapped_column(String(8), nullable=False, comment="关键词口径快照")
    # 分项判定快照。名次指标要从这份证据回读，所以题面里的分项列表也得是当时的：
    # 事后给一道题补分项，会把它在历史运行里的命中判定一起改掉
    expect_parts: Mapped[list[list[str]] | None] = mapped_column(
        JSON, comment="分项判定关键词快照；单部分题为空"
    )
    review_note: Mapped[str | None] = mapped_column(String(512), comment="复核要点快照")
    hit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, comment="前 K 个召回片段是否含预期依据（只看片段原文）"
    )
    recall_by_k: Mapped[dict] = mapped_column(JSON, nullable=False, comment="各 K 是否命中")
    retrieved: Mapped[list] = mapped_column(JSON, nullable=False, comment="召回片段与出处")
    answer: Mapped[str | None] = mapped_column(Text, comment="发给用户的回答；只测召回时为空")
    draft_leaks: Mapped[list] = mapped_column(
        JSON, nullable=False, comment="模型原文里资料未给出的出处指针"
    )
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, comment="本题耗时")
    # 三态：NULL 未评 / True 回答可接受 / False 不可接受。
    # 不用字符串枚举：人工核对的结论本质是一个二元判断，多出来的只有"还没看"这一态
    review_ok: Mapped[bool | None] = mapped_column(
        Boolean, comment="人工评价：回答有依据（未覆盖题为如实说明不足）"
    )
    review_comment: Mapped[str | None] = mapped_column(String(512), comment="人工评价备注")
    reviewed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="SET NULL"), comment="评价人 ID"
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, comment="评价时间")
