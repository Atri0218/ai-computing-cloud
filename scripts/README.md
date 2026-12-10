# scripts

一次性脚本目录（只在本地/初始化时执行，不参与业务代码）。

| 脚本 | 用途 | 前置条件 |
| --- | --- | --- |
| `create_db.py` | 按 `.env.dev` 中的 DB_HOST/PORT/USER/PASSWORD/NAME 创建数据库（utf8mb4） | MySQL 服务已启动，账号已存在 |
| `seed_user.py` | 创建管理员 `admin`，口令随机生成并打印（可设 `SEED_ADMIN_PASSWORD` 固定） | 数据库已建表（`alembic upgrade head`） |
| `kb_ingest.py` | 批量入库：扫描目录里的 pdf/md/txt，分块 → bge-m3 向量化 → 写 Chroma | `ollama serve` + `ollama pull bge-m3`，MySQL 可用 |

```bash
uv run python scripts/create_db.py
uv run alembic upgrade head
uv run python scripts/seed_user.py
uv run python scripts/kb_ingest.py --dry-run   # 先看会入库哪些文件
uv run python scripts/kb_ingest.py             # 真正灌库
```
