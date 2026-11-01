# 迁移脚本目录

- 一个业务模块一个迁移文件，文件名带日期与 slug，便于多人并行开发时合并；
- 生成：`uv run alembic revision --autogenerate -m "描述"`；
- 生产环境禁止手工改表，必须走迁移。
