from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from .api.authorized_events import router as events_router
from .api.routes import router
from .api.word_import_routes import router as word_import_router
from .core.config import get_settings
from .db.session import init_db
from .services.deps import get_tts
from .services.rate_limit import client_group_key, limiter, request_client_ip, should_limit
from .services.singleton import acquire_engine_lock, release_engine_lock

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# Upstream URLs can carry a signed audio link or a viewer query; do not log them.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


_settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    log = logging.getLogger("ailive")
    # 调度引擎状态只在进程内存里，多 worker 会各持一份导致播报错乱，这里用文件锁独占数据目录
    ok, detail = acquire_engine_lock(_settings.data_dir)
    if not ok:
        logging.getLogger("ailive").error(
            "拒绝启动：调度引擎只能由单进程运行（%s）。请去掉 --workers N（N>1）后重启。", detail
        )
        raise RuntimeError(f"engine lock not acquired: {detail}")
    _db_hint = _settings.database_url_hint()
    if _db_hint:
        # 只警告不拒绝：旧部署可能确实把库放在外部盘，强行阻止会打断已跑起来的业务
        logging.getLogger("ailive").warning("数据目录与数据库位置不一致：%s", _db_hint)
    init_db()
    from .services.word_v2.jobs import start_background_worker, stop_background_worker
    if _settings.word_import_v2_enabled:
        start_background_worker()
    _settings.audio_dir.mkdir(parents=True, exist_ok=True)
    await _resume_running_tasks()
    try:
        yield
    finally:
        if _settings.word_import_v2_enabled:
            stop_background_worker()
        release_engine_lock()


async def _resume_running_tasks() -> None:
    """服务重启后把库里状态为 running 的任务重新挂到调度引擎，避免"显示直播中但没反应"。"""
    from sqlmodel import Session, select

    from .db.session import engine
    from .models import LiveTask, TaskStatus
    from .services.deps import get_engine
    from .services.live_start_gate import WAIT_FOR_LIVE_INTENT

    try:
        with Session(engine) as s:
            tasks = s.exec(select(LiveTask).where(LiveTask.status == TaskStatus.RUNNING.value)).all()
    except Exception:  # noqa: BLE001
        logging.getLogger("ailive").exception("恢复运行中任务失败")
        return
    eng = get_engine()
    for t in tasks:
        try:
            if (t.schedule_config or {}).get(WAIT_FOR_LIVE_INTENT) is True:
                await eng.start(t, wait_for_live=True)
            else:
                await eng.start(t)
            logging.getLogger("ailive").info("已恢复任务 %s（%s）", t.id, t.name)
        except Exception:  # noqa: BLE001
            logging.getLogger("ailive").exception("恢复任务 %s 失败", t.id)


app = FastAPI(title="Liora 自建服务端", version=_settings.version, lifespan=lifespan)

# 内部使用：默认不放行跨域；确需从别的域访问控制台时用 CORS_ALLOW_ORIGINS 配白名单
_origins = _settings.cors_origins()
if _origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    """按「客户端 IP + 读/写分组」做进程内滑动窗口限流。

    只挡 HTTP 接口；静态音频与健康检查豁免，避免监控轮询或并发取音频被误伤。
    """
    group = should_limit(request.url.path, request.method)
    if group is not None and _settings.rate_limit_per_minute > 0:
        host = request_client_ip(request, _settings.trusted_proxies)
        cost = _settings.rate_limit_write_cost if group == "write" else 1
        ok, wait = limiter.allow(
            client_group_key(host, group),
            max(1, _settings.rate_limit_per_minute // max(1, cost)),
        )
        if not ok:
            return JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后再试"},
                headers={"Retry-After": str(wait)},
            )
    return await call_next(request)


app.include_router(router)
app.include_router(events_router)
app.include_router(word_import_router)
@app.get("/static/audio/{tag}/{name}", include_in_schema=False)
def serve_audio(tag: str, name: str):
    from .services.media_url import authorized
    if not authorized(tag, name):
        raise HTTPException(404, "音频不存在")
    path = _settings.audio_dir / name
    if not path.is_file() or path.is_symlink():
        raise HTTPException(404, "音频不存在")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600", "Referrer-Policy": "no-referrer"})

# 手机端安装包与更新清单：只读静态目录，路径穿越由 StaticFiles 自己挡
app.mount("/static/client", StaticFiles(directory=str(_settings.client_dir)), name="client")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/api/v1/console")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "ws_roles": ["console", "monitor", "viewer"],
        "version": _settings.version,
        "rate_limit": limiter.stats(),
        # TTS 上游健康：短路中说明密钥或网络有问题，正在用降级音色顶着
        "tts": get_tts().upstream_health(),
    }
