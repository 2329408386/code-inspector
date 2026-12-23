"""code-inspector 入口：./run.sh（或 uv run main.py）

一个进程同时提供网页、HTTP 接口，并用后台线程执行扫描任务。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from logging.handlers import TimedRotatingFileHandler

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from src.api import router
from src.engine.runtime import Runtime
from src.util.settings import ROOT, Settings, load_settings, use_tools

LOG_FILE = ROOT / "logs" / "code-inspector.log"   # 每天零点切分，保留 14 天
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging() -> None:
    LOG_FILE.parent.mkdir(exist_ok=True)
    file_handler = TimedRotatingFileHandler(LOG_FILE, when="midnight", backupCount=14, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, handlers=[logging.StreamHandler(), file_handler])


def create_app(settings: Settings) -> FastAPI:
    runtime = Runtime(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        runtime.start()
        yield
        runtime.stop()

    app = FastAPI(title="code-inspector", lifespan=lifespan)
    app.state.runtime = runtime
    app.include_router(router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict:
        return {"ok": True}

    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
    return app


if __name__ == "__main__":
    setup_logging()
    use_tools()
    settings = load_settings()
    # log_config=None：uvicorn 不再单独配置日志，启动和访问日志也进入上面的文件
    uvicorn.run(create_app(settings), host=settings.server.host, port=settings.server.port, log_config=None)
