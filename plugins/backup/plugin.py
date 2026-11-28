"""目录备份插件。

接口（全部需要登录面板）：
    GET    /api/p/backup/config              当前备份目录与保留份数
    POST   /api/p/backup/config              修改配置 {"dirs":[...],"keep":3}
    POST   /api/p/backup/create              立即备份 {"dirs":[...],"note":"..."}
    GET    /api/p/backup/list                已有备份
    GET    /api/p/backup/download?name=x.tar.gz
    DELETE /api/p/backup/{name}              删除某份备份
    POST   /api/p/backup/prune               只保留最近 N 份
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import FileResponse

from app import auth, config

router = APIRouter(tags=["backup"])

ctx = None

NAME_RE = re.compile(r"^backup-\d{8}-\d{6}\.tar\.gz$")
DEFAULT_KEEP = 3


def register(_ctx):
    global ctx
    ctx = _ctx
    cfg = ctx.get_state("config")
    if not isinstance(cfg, dict):
        ctx.set_state("config", {"dirs": [], "keep": DEFAULT_KEEP})
    ctx.log("目录备份插件已加载")


def _backup_dir() -> Path:
    path = ctx.data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _config() -> dict:
    cfg = ctx.get_state("config", {})
    if not isinstance(cfg, dict):
        cfg = {}
    dirs = cfg.get("dirs") if isinstance(cfg.get("dirs"), list) else []
    keep = cfg.get("keep")
    keep = int(keep) if isinstance(keep, int) and keep > 0 else DEFAULT_KEEP
    return {"dirs": [str(d) for d in dirs], "keep": min(keep, 30)}


def _check_dirs(raw: list) -> list:
    """校验备份目录：绝对路径、存在且位于面板可访问根目录内。"""
    root = Path(config.FILE_ROOT).resolve()
    cleaned = []
    for item in raw:
        try:
            path = Path(str(item)).expanduser().resolve()
        except (OSError, RuntimeError):
            raise HTTPException(400, "路径无法解析：%s" % item)
        if path != root and root not in path.parents:
            raise HTTPException(403, "路径超出面板允许范围：%s" % path)
        if not path.exists():
            raise HTTPException(404, "目录不存在：%s" % path)
        if not path.is_dir():
            raise HTTPException(400, "不是目录：%s" % path)
        cleaned.append(path)
    return cleaned


def _list_backups() -> list:
    rows = []
    for entry in sorted(_backup_dir().glob("backup-*.tar.gz")):
        try:
            stat = entry.stat()
        except OSError:
            continue
        rows.append({"name": entry.name, "size": stat.st_size, "mtime": int(stat.st_mtime)})
    rows.sort(key=lambda r: r["name"], reverse=True)
    return rows


@router.get("/config", dependencies=[Depends(auth.require_user)])
def get_config():
    return {**_config(), "backup_dir": str(_backup_dir())}


@router.post("/config", dependencies=[Depends(auth.require_user)])
def set_config(payload: dict = Body(...)):
    dirs_raw = payload.get("dirs")
    if dirs_raw is None:
        dirs = _config()["dirs"]
    else:
        if not isinstance(dirs_raw, list):
            raise HTTPException(400, "dirs 必须是数组")
        dirs = [str(p.resolve()) for p in _check_dirs(dirs_raw)]
    keep = payload.get("keep", _config()["keep"])
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        raise HTTPException(400, "keep 必须是整数")
    keep = max(1, min(keep, 30))
    ctx.set_state("config", {"dirs": dirs, "keep": keep})
    ctx.log("备份配置已更新：%d 个目录，保留 %d 份" % (len(dirs), keep))
    return {"ok": True, **_config()}


@router.post("/create", dependencies=[Depends(auth.require_user)])
def create(payload: dict = Body(default={})):
    dirs_raw = payload.get("dirs") if isinstance(payload, dict) else None
    if dirs_raw:
        dirs = _check_dirs(dirs_raw)
    else:
        cfg = _config()
        if not cfg["dirs"]:
            raise HTTPException(400, "还没有配置备份目录，请先 POST /config 或直接传 dirs")
        dirs = _check_dirs(cfg["dirs"])

    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = "backup-%s.tar.gz" % stamp
    target = _backup_dir() / name

    # tar 支持多次 -C，可把多个目录收进同一个包
    cmd = ["tar", "-czf", str(target)]
    for path in dirs:
        cmd += ["-C", str(path.parent), path.name]

    code, out, err = ctx.run(cmd, timeout=600)
    if code != 0 or not target.is_file():
        if target.exists():
            target.unlink(missing_ok=True)
        ctx.log("备份失败：%s" % (err or "tar 返回非 0"), "error")
        raise HTTPException(500, "备份失败：%s" % (err.strip() or "tar 退出码 %d" % code))

    size = target.stat().st_size
    ctx.log("已创建备份 %s（%d 字节，%d 个目录）" % (name, size, len(dirs)))

    keep = _config()["keep"]
    removed = _prune(keep)
    return {
        "ok": True,
        "name": name,
        "size": size,
        "dirs": [str(p) for p in dirs],
        "removed": removed,
        "path": str(target),
    }


def _prune(keep: int) -> list:
    rows = _list_backups()
    removed = []
    for row in rows[keep:]:
        try:
            (_backup_dir() / row["name"]).unlink()
            removed.append(row["name"])
        except OSError:
            pass
    if removed:
        ctx.log("按保留策略清理备份：%s" % ", ".join(removed))
    return removed


@router.get("/list", dependencies=[Depends(auth.require_user)])
def list_backups():
    rows = _list_backups()
    total = sum(r["size"] for r in rows)
    return {"count": len(rows), "total_bytes": total, "backups": rows,
            "backup_dir": str(_backup_dir())}


@router.get("/download", dependencies=[Depends(auth.require_user)])
def download(name: str):
    if not NAME_RE.match(name or ""):
        raise HTTPException(400, "文件名不合法")
    target = _backup_dir() / name
    if not target.is_file():
        raise HTTPException(404, "备份不存在")
    return FileResponse(str(target), filename=name, media_type="application/gzip")


@router.delete("/{name}", dependencies=[Depends(auth.require_user)])
def delete(name: str):
    if not NAME_RE.match(name or ""):
        raise HTTPException(400, "文件名不合法")
    target = _backup_dir() / name
    if not target.is_file():
        raise HTTPException(404, "备份不存在")
    target.unlink()
    ctx.log("已删除备份 %s" % name, "warn")
    return {"ok": True, "name": name}


@router.post("/prune", dependencies=[Depends(auth.require_user)])
def prune(payload: dict = Body(default={})):
    keep = payload.get("keep", _config()["keep"]) if isinstance(payload, dict) else _config()["keep"]
    try:
        keep = max(1, min(int(keep), 30))
    except (TypeError, ValueError):
        raise HTTPException(400, "keep 必须是整数")
    removed = _prune(keep)
    return {"ok": True, "keep": keep, "removed": removed}


def health(_ctx):
    rows = _list_backups()
    latest_age = None
    if rows:
        try:
            mtime = (_backup_dir() / rows[0]["name"]).stat().st_mtime
            latest_age = int((time.time() - mtime) // 3600)
        except OSError:
            latest_age = None
    cfg = _config()
    return {
        "status": "ok" if cfg["dirs"] else "warn",
        "count": len(rows),
        "total_bytes": sum(r["size"] for r in rows),
        "latest_age_hours": latest_age,
        "dirs": cfg["dirs"],
        "keep": cfg["keep"],
        "tar": bool(__import__("shutil").which("tar")),
    }
