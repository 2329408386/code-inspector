"""HTTP 接口，统一前缀 /api，按资源分文件：

  deps.py     公共依赖：CurrentUser 需要登录，AdminUser 需要管理员
  auth.py     登录、退出、用户管理
  configs.py  配置中心（所有配置类型共用一套接口，带版本、导入导出）
  tasks.py    扫描任务、问题列表、人工判断
  evals.py    评测（重复执行 N 轮）与 L4 建议
"""
from fastapi import APIRouter

from . import auth, configs, evals, tasks

router = APIRouter(prefix="/api")
for module in (auth, configs, tasks, evals):
    router.include_router(module.router)
