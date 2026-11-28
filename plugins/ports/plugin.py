"""端口占用插件。

接口（全部需要登录面板）：
    GET  /api/p/ports/list             监听端口列表
    GET  /api/p/ports/port/{port}      指定端口是谁在用
    POST /api/p/ports/kill             结束进程（需 confirm=true）
"""
from __future__ import annotations

import re
import shutil
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from app import auth

router = APIRouter(tags=["ports"])

ctx = None

_PID_RE = re.compile(r"pid=(\d+)")
_PROC_RE = re.compile(r'users:\(\("([^"]+)"')
_PRIVILEGED = {1, 2}


def register(_ctx):
    global ctx
    ctx = _ctx
    ctx.log("端口占用插件已加载")


def _parse(ss_output: str) -> list:
    """解析 `ss -lntup` 输出。列：Netid State Recv-Q Send-Q Local Peer Process。"""
    rows = []
    for line in ss_output.splitlines()[1:]:
        parts = line.split(None, 6)
        if len(parts) < 5:
            continue
        proto, state, recvq, sendq, local = parts[0], parts[1], parts[2], parts[3], parts[4]
        peer = parts[5] if len(parts) > 5 else ""
        proc_field = parts[6] if len(parts) > 6 else ""

        port = None
        if local.startswith("["):
            # [::]:8899 或 [::1]:80
            m = re.search(r"\]:(\d+)$", local)
            port = int(m.group(1)) if m else None
        elif ":" in local:
            tail = local.rsplit(":", 1)[1]
            port = int(tail) if tail.isdigit() else None
        if port is None:
            continue

        pid_m = _PID_RE.search(proc_field)
        proc_m = _PROC_RE.search(proc_field)
        pid = int(pid_m.group(1)) if pid_m else None
        process = proc_m.group(1) if proc_m else ""

        rows.append(
            {
                "proto": proto,
                "state": state,
                "local": local,
                "peer": peer,
                "port": port,
                "pid": pid,
                "process": process,
                "wildcard": local.startswith("0.0.0.0:") or local.startswith("[::]:"),
            }
        )
    rows.sort(key=lambda r: (r["port"], r["proto"]))
    return rows


@router.get("/list", dependencies=[Depends(auth.require_user)])
def list_ports():
    if not shutil.which("ss"):
        raise HTTPException(501, "系统没有 ss 命令（iproute2），无法读取端口")
    code, out, err = ctx.run(["ss", "-lntup"], timeout=15)
    # 普通用户拿不到进程信息时 ss 会在 stderr 提示，仍返回端口
    if code != 0 and not out:
        raise HTTPException(500, "ss 执行失败：%s" % (err or "未知错误"))
    rows = _parse(out)
    return {"count": len(rows), "ports": rows, "note": err or ""}


@router.get("/port/{port}", dependencies=[Depends(auth.require_user)])
def who(port: int):
    code, out, _ = ctx.run(["ss", "-lntup"], timeout=15)
    rows = [r for r in _parse(out if code == 0 else "") if r["port"] == int(port)]
    return {"port": int(port), "count": len(rows), "items": rows}


@router.post("/kill", dependencies=[Depends(auth.require_user)])
def kill(payload: dict = Body(...)):
    pid = payload.get("pid")
    confirm = payload.get("confirm")
    sig = str(payload.get("signal") or "TERM").upper()
    if sig not in ("TERM", "KILL", "HUP"):
        raise HTTPException(400, "只支持 TERM / KILL / HUP 信号")
    if not isinstance(pid, int) or pid <= 0:
        raise HTTPException(400, "pid 必须是正整数")
    if pid in _PRIVILEGED:
        raise HTTPException(403, "拒绝操作内核关键进程 pid=%d" % pid)
    if not confirm:
        raise HTTPException(400, "危险操作，需要传 confirm=true 确认")

    code, out, err = ctx.run(["kill", "-%s" % sig, str(pid)], timeout=10)
    if code != 0:
        raise HTTPException(500, "结束进程失败：%s" % (err or "进程可能不存在"))
    ctx.log("已向 pid=%d 发送 SIG%s" % (pid, sig), "warn")
    return {"ok": True, "pid": pid, "signal": sig, "message": out or "信号已发送"}


def health(_ctx):
    return {
        "status": "ok" if shutil.which("ss") else "warn",
        "ss": shutil.which("ss") or "",
        "kill": shutil.which("kill") or "builtin",
    }
