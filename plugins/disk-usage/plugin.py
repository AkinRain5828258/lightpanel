"""磁盘占用分析插件。

接口（全部需要登录面板）：
    GET  /api/p/disk-usage/overview                  各挂载点容量
    GET  /api/p/disk-usage/du?path=/var&depth=1      目录体积排行
    GET  /api/p/disk-usage/files?path=/var&min_mb=100 大文件排行
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from app import auth, config

router = APIRouter(tags=["disk-usage"])

ctx = None
_last_scan = {}


def register(_ctx):
    global ctx
    ctx = _ctx
    ctx.log("磁盘占用分析插件已加载")


def _guard(raw: str) -> Path:
    """解析路径并限制在 PANEL_FILE_ROOT 内。"""
    root = Path(config.FILE_ROOT).resolve()
    try:
        target = Path(raw or "/").expanduser().resolve()
    except (OSError, RuntimeError):
        raise HTTPException(400, "路径无法解析")
    if target != root and root not in target.parents:
        raise HTTPException(403, "路径超出面板允许的范围")
    if not target.exists():
        raise HTTPException(404, "路径不存在")
    if not target.is_dir():
        raise HTTPException(400, "请传入目录")
    return target


@router.get("/overview", dependencies=[Depends(auth.require_user)])
def overview():
    """逐行读取 /proc/mounts，只保留真实块设备挂载点。"""
    rows = []
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise HTTPException(500, "读取挂载表失败：%s" % exc)

    skip_fs = {
        "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2",
        "overlay", "squashfs", "securityfs", "debugfs", "tracefs", "pstore",
        "bpf", "mqueue", "hugetlbfs", "fusectl", "configfs", "ramfs",
        "autofs", "nsfs", "efivarfs",
    }
    seen = set()
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        device, mount, fstype = parts[0], parts[1], parts[2]
        if fstype in skip_fs or mount in seen or not Path(mount).is_dir():
            continue
        try:
            usage = shutil.disk_usage(mount)
        except OSError:
            continue
        seen.add(mount)
        total = usage.total
        rows.append(
            {
                "device": device,
                "mount": mount,
                "fstype": fstype,
                "total": total,
                "used": usage.used,
                "free": usage.free,
                "percent": round(usage.used * 100.0 / total, 1) if total else 0.0,
            }
        )
    rows.sort(key=lambda r: (-r["percent"], r["mount"]))
    return {"mounts": rows}


@router.get("/du", dependencies=[Depends(auth.require_user)])
def du(path: str = "/", depth: int = 1, limit: int = 20):
    """用 du 统计一级目录体积，按大小倒序返回。"""
    target = _guard(path)
    depth = max(1, min(int(depth or 1), 3))
    limit = max(1, min(int(limit or 20), 100))

    code, out, err = ctx.run(
        ["du", "-x", "--max-depth=%d" % depth, "-B1", str(target)],
        timeout=120,
    )
    if code != 0 and not out:
        raise HTTPException(500, "du 执行失败：%s" % (err or "未知错误"))

    items = []
    for line in out.splitlines():
        if "\t" not in line:
            continue
        size, name = line.split("\t", 1)
        try:
            size = int(size)
        except ValueError:
            continue
        if Path(name).resolve() == target:
            continue
        items.append({"path": name, "bytes": size})

    items.sort(key=lambda r: -r["bytes"])
    total = sum(r["bytes"] for r in items)
    _last_scan["du"] = {"path": str(target), "at": int(time.time()), "count": len(items)}
    return {"path": str(target), "depth": depth, "items": items[:limit], "total_bytes": total}


@router.get("/files", dependencies=[Depends(auth.require_user)])
def files(path: str = "/", min_mb: int = 100, limit: int = 20):
    """找出超过阈值的大文件。"""
    target = _guard(path)
    min_bytes = max(1, int(min_mb or 100)) * 1024 * 1024
    limit = max(1, min(int(limit or 20), 100))

    code, out, err = ctx.run(
        ["find", str(target), "-xdev", "-type", "f", "-size", "+%dk" % (min_bytes // 1024),
         "-printf", "%s\\t%p\\n"],
        timeout=120,
    )
    if code != 0 and not out:
        raise HTTPException(500, "find 执行失败：%s" % (err or "未知错误"))

    items = []
    for line in out.splitlines():
        if "\t" not in line:
            continue
        size, name = line.split("\t", 1)
        try:
            items.append({"path": name, "bytes": int(size)})
        except ValueError:
            continue
    items.sort(key=lambda r: -r["bytes"])
    _last_scan["files"] = {"path": str(target), "at": int(time.time()), "count": len(items)}
    return {"path": str(target), "min_mb": min_bytes // (1024 * 1024), "items": items[:limit]}


def health(_ctx):
    du_ok = shutil.which("du") is not None
    find_ok = shutil.which("find") is not None
    return {
        "status": "ok" if du_ok and find_ok else "warn",
        "du": du_ok,
        "find": find_ok,
        "last_scan": _last_scan,
        "file_root": str(config.FILE_ROOT),
    }
