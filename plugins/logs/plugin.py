"""日志查看插件。

接口（全部需要登录面板）：
    GET  /api/p/logs/roots                          可访问的日志目录
    GET  /api/p/logs/list?path=/var/log             目录内文件
    GET  /api/p/logs/tail?path=/var/log/syslog      尾部内容（可 grep）
    GET  /api/p/logs/journal?unit=nginx&lines=200   systemd 日志
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from app import auth, config

router = APIRouter(tags=["logs"])

ctx = None

DEFAULT_ROOTS = [
    "/var/log",
    "/var/www",
    "/etc/nginx",
    str(config.DATA_DIR),
]

MAX_TAIL_BYTES = 1024 * 1024
MAX_LIST = 300


def register(_ctx):
    global ctx
    ctx = _ctx
    roots = ctx.get_state("roots")
    if not isinstance(roots, list) or not roots:
        ctx.set_state("roots", DEFAULT_ROOTS)
    ctx.log("日志查看插件已加载")


def _roots() -> list:
    roots = ctx.get_state("roots", DEFAULT_ROOTS)
    if not isinstance(roots, list):
        return DEFAULT_ROOTS
    return [str(r) for r in roots if str(r).strip()]


def _resolve(raw: str, want_file: bool) -> Path:
    try:
        target = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        raise HTTPException(400, "路径无法解析")
    allowed = False
    for root in _roots():
        try:
            root_path = Path(root).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if target == root_path or root_path in target.parents:
            allowed = True
            break
    if not allowed:
        raise HTTPException(403, "该路径不在日志白名单内，可在插件 state.json 的 roots 中追加")
    if not target.exists():
        raise HTTPException(404, "路径不存在")
    if want_file and not target.is_file():
        raise HTTPException(400, "目标不是普通文件")
    return target


@router.get("/roots", dependencies=[Depends(auth.require_user)])
def roots():
    return {"roots": _roots(), "data_dir": str(config.DATA_DIR)}


@router.get("/list", dependencies=[Depends(auth.require_user)])
def list_dir(path: str = "/var/log", limit: int = 100):
    folder = _resolve(path, want_file=False)
    if not folder.is_dir():
        raise HTTPException(400, "请传入目录")
    limit = max(1, min(int(limit or 100), MAX_LIST))
    rows = []
    try:
        for entry in folder.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            rows.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "is_dir": entry.is_dir(),
                    "size": stat.st_size,
                    "mtime": int(stat.st_mtime),
                }
            )
    except PermissionError as exc:
        raise HTTPException(403, "无权限读取该目录：%s" % exc)
    rows.sort(key=lambda r: (-r["is_dir"], -r["mtime"]))
    return {"path": str(folder), "count": len(rows), "items": rows[:limit]}


@router.get("/tail", dependencies=[Depends(auth.require_user)])
def tail(path: str, lines: int = 200, grep: str = "", ignore_case: bool = True):
    """只读取文件尾部最多 1MB，避免大文件把内存吃满。"""
    target = _resolve(path, want_file=True)
    lines = max(1, min(int(lines or 200), 2000))
    try:
        size = target.stat().st_size
        with open(target, "rb") as fh:
            if size > MAX_TAIL_BYTES:
                fh.seek(size - MAX_TAIL_BYTES)
            data = fh.read()
    except PermissionError as exc:
        raise HTTPException(403, "无权限读取该文件：%s" % exc)
    except OSError as exc:
        raise HTTPException(500, "读取失败：%s" % exc)

    text = data.decode("utf-8", "replace")
    rows = text.splitlines()
    if grep:
        needle = grep.lower() if ignore_case else grep
        rows = [
            line for line in rows
            if (needle in (line.lower() if ignore_case else line))
        ]
    selected = rows[-lines:]
    return {
        "path": str(target),
        "size": size,
        "matched": len(rows),
        "returned": len(selected),
        "lines": selected,
    }


@router.get("/journal", dependencies=[Depends(auth.require_user)])
def journal(unit: str = "", lines: int = 200):
    lines = max(1, min(int(lines or 200), 2000))
    cmd = ["journalctl", "--no-pager", "-n", str(lines)]
    if unit:
        cmd[1:1] = ["-u", unit]
    code, out, err = ctx.run(cmd, timeout=30)
    if code != 0 and not out:
        raise HTTPException(500, "journalctl 执行失败：%s" % (err or "无 systemd 环境？"))
    return {"unit": unit or "(全部)", "lines": out.splitlines(), "stderr": err}


def health(_ctx):
    readable = []
    for root in _roots():
        try:
            readable.append({"root": root, "ok": Path(root).exists()})
        except OSError:
            readable.append({"root": root, "ok": False})
    return {"status": "ok", "roots": readable}
