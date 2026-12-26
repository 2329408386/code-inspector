"""HTTP 接口，统一前缀 /api，按资源分文件：

  deps.py     公共依赖：CurrentUser 需要登录，AdminUser 需要管理员
  auth.py     登录、退出、用户管理
  configs.py  配置中心（代码仓、检查主题、模型共用一套接口，带版本）
  tasks.py    扫描任务、问题列表、人工判断
  stats.py    统计：各阶段漏斗、按规则统计、模型成本
  evals.py    评测（重复执行 N 轮）与 L4 建议
  uploads.py  导入代码（上传压缩包或目录），每次导入一个版本
"""
from fastapi import APIRouter

from . import auth, configs, evals, stats, tasks, uploads

router = APIRouter(prefix="/api")
for module in (auth, configs, tasks, stats, evals, uploads):
    router.include_router(module.router)
