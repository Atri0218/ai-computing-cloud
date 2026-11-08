"""知识库评估运行模型 -> t_kb_eval_run。

一次跑批一行，进度与结果都写在这：running 期间逐题更新 ``done`` / ``current_case_no``，
收尾时一次性写入指标、报表与终态。

为什么要把跑批落库而不是只留在内存：
1. 报表里"有依据的回答比例"那一栏原本写着"待人工填写"，没有行可写就永远填不上；
2. 两次运行的对比必须有第三处真相——进程内的任务表重启即清空，
   上周那次跑到 8/10 的记录和今天这次谁也不认识谁；
3. 命中率要能在语料改版前后连着看趋势，趋势只能从表里查。

改题目、改关键词都不会回头影响已经落库的这一次，那是 t_kb_eval_run_item
逐题快照的职责；进程重启留下的 running 行由启动时的收尾逻辑改成 failed。

`run_no` 是对外的那 12 位十六进制号（URL 里用的就是它），与自增主键分开：
主键给别人当外键太暴露（能数出一共跑过多少次），而轮询接口早就在用 run_no 了。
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
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class KbEvalRun(Base, TimestampMixin):
    """一次评估跑批的头部信息。"""

    __tablename__ = "t_kb_eval_run"
    __table_args__ = (
        UniqueConstraint("run_no", name="uq_kb_eval_run_no"),
        {"comment": "知识库评估跑批记录表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="对外的任务号")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="running",
        comment="状态: running 跑批中/succeeded 已完成/failed 失败或中断",
    )
    k: Mapped[int] = mapped_column(Integer, nullable=False, comment="判定命中所用的检索条数")
    k_sweep: Mapped[list[int]] = mapped_column(JSON, nullable=False, comment="参数对比的 K 列表")
    generate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, comment="是否跑了生成段（False 为只测召回）"
    )
    write_file: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, comment="跑完是否覆盖了报表文件"
    )
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="本轮题数")
    done: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已完成题数")
    # 正在跑哪一道题。跟着逐题结果一起写，中断的行才能自己说明"跑到 Q4 停的"
    current_case_no: Mapped[str | None] = mapped_column(String(16), comment="正在跑的题目编号")
    # 跑批当时的语料台账与模型参数快照。不快照的话，第二天看昨天的命中率就不知道
    # 那个数字是在几篇文档、哪个嵌入模型下跑出来的
    stats: Mapped[dict | None] = mapped_column(JSON, comment="语料台账与模型参数快照")
    summary: Mapped[dict | None] = mapped_column(JSON, comment="各项指标（与报表同源）")
    report: Mapped[str | None] = mapped_column(
        # 逐题证据带片段全文之后，30 题那一份报表实测 126 KB；MySQL 的 TEXT 上限是 65535 字节
        # （不是字符），收尾写库会 1406 截断，整轮指标与报表都落不进去。
        Text().with_variant(mysql.LONGTEXT(), "mysql"),
        comment="Markdown 报表全文",
    )
    report_path: Mapped[str | None] = mapped_column(String(512), comment="报表文件路径，未写盘为空")
    error: Mapped[str | None] = mapped_column(String(512), comment="失败或中断原因")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, comment="结束时间")
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="SET NULL"), comment="发起人 ID"
    )
