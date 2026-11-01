"""Schema 包。

本包不做 re-export：全仓库统一按模块全路径导入（如
``from app.schemas.common import Page``），避免"新增一个 Schema 就得同步改
__init__"的维护税，也让两套导入风格并存的老问题不再复现。
"""
