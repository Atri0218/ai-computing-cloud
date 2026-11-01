"""v1 业务端点集合。

新增模块流程（3-5 人并行开发时的标准动作）：
1. 建 app/models/xxx.py + app/repositories/xxx.py + app/services/xxx.py；
2. 建 app/schemas/xxx.py；
3. 在此目录加 endpoints/xxx.py，并在 v1/router.py 注册一行。
"""
