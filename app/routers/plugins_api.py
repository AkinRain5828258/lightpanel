"""插件管理接口。"""
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response

from .. import auth, plugins

router = APIRouter(
    prefix="/api/plugins",
    tags=["plugins"],
    dependencies=[Depends(auth.require_user)],
)


def _fail(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


@router.get("")
def list_plugins() -> dict:
    return plugins.describe()


@router.get("/sample")
def sample_plugin() -> Response:
    data = plugins.sample_zip()
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="lightpanel-plugin-sample.zip"'},
    )


@router.post("/install")
async def install_plugin(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
) -> dict:
    data = await file.read()
    try:
        meta = plugins.install_zip(data, overwrite=overwrite)
    except FileExistsError:
        raise _fail(409, "已存在同名插件，确认覆盖后再试")
    except ValueError as exc:
        raise _fail(400, str(exc))
    return {"ok": True, "plugin": meta}


@router.post("/restart")
def restart_panel() -> dict:
    ok = plugins.restart_panel()
    if not ok:
        raise _fail(500, "重启失败，请手动执行 systemctl restart lightpanel")
    return {"ok": True, "message": "面板正在重启，几秒后自动恢复"}


@router.post("/{plugin_id}/toggle")
def toggle_plugin(plugin_id: str, payload: dict = Body(...)) -> dict:
    enabled = bool(payload.get("enabled", True))
    try:
        return plugins.set_enabled(plugin_id, enabled)
    except ValueError as exc:
        raise _fail(400, str(exc))


@router.get("/{plugin_id}/log")
def plugin_log(plugin_id: str, lines: int = Query(300, ge=1, le=2000)) -> dict:
    try:
        return plugins.read_log(plugin_id, lines=lines)
    except ValueError as exc:
        raise _fail(400, str(exc))


@router.get("/{plugin_id}/health")
def plugin_health(plugin_id: str) -> dict:
    try:
        return plugins.run_health(plugin_id)
    except ValueError as exc:
        raise _fail(400, str(exc))


@router.delete("/{plugin_id}")
def delete_plugin(plugin_id: str) -> dict:
    try:
        return plugins.remove(plugin_id)
    except ValueError as exc:
        raise _fail(400, str(exc))
