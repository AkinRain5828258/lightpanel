"""LightPanel 入口。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config, db, monitor, plugins
from .routers import (
    auth_routes,
    cron,
    files,
    firewall,
    plugins_api,
    services,
    sites,
    system,
    terminal,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    sampler = monitor.Sampler()
    sampler.start()
    plugins.load_all(_app)
    plugins.startup_all()
    try:
        yield
    finally:
        plugins.shutdown_all()
        sampler.stop()


app = FastAPI(
    title=config.APP_NAME,
    version=config.VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def guard(request: Request, call_next):
    # 跨站请求防护：所有写操作必须带自定义请求头（浏览器跨站无法伪造）
    if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.url.path.startswith("/api/"):
        exempt = ("/api/auth/login", "/api/auth/setup")
        if request.url.path not in exempt and request.headers.get("x-requested-with") != "LightPanel":
            return JSONResponse({"detail": "缺少请求标识，已拒绝跨站请求"}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self' ws: wss:; frame-ancestors 'none'",
    )
    return response


app.mount("/static", StaticFiles(directory=str(config.WEB_DIR / "static"), check_dir=False), name="static")

app.include_router(auth_routes.router)
app.include_router(system.router)
app.include_router(files.router)
app.include_router(sites.router)
app.include_router(services.router)
app.include_router(cron.router)
app.include_router(firewall.router)
app.include_router(terminal.router)
app.include_router(plugins_api.router)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "version": config.VERSION}


@app.get("/login")
def login_page() -> FileResponse:
    return FileResponse(config.WEB_DIR / "login.html")


@app.get("/")
def index(request: Request):
    user = auth.get_user(request)
    page = "index.html" if user else "login.html"
    return FileResponse(config.WEB_DIR / page)
