"""系统服务与进程管理。"""
import re

import psutil
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, shell

router = APIRouter(prefix="/api", tags=["services"], dependencies=[Depends(auth.require_user)])

UNIT_RE = re.compile(r"^[A-Za-z0-9@:._\-]+$")
ACTIONS = {"start", "stop", "restart", "reload", "enable", "disable"}


def check_unit(name: str) -> str:
    if not UNIT_RE.match(name or ""):
        raise HTTPException(status_code=400, detail="服务名不合法")
    return name


@router.get("/services")
def list_services() -> dict:
    code, out, err = shell.run(
        ["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--no-pager", "--plain"],
        timeout=20,
    )
    if code != 0:
        return {"available": False, "message": err or out, "services": []}
    enabled_map = {}
    code2, out2, _ = shell.run(
        ["systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager"], timeout=20
    )
    if code2 == 0:
        for line in out2.splitlines():
            fields = line.split()
            if len(fields) >= 2:
                enabled_map[fields[0]] = fields[1]
    services = []
    for line in out.splitlines():
        line = line.strip().lstrip("●").strip()
        if not line:
            continue
        fields = line.split(None, 4)
        if len(fields) < 4:
            continue
        unit, load, active, sub = fields[0], fields[1], fields[2], fields[3]
        desc = fields[4] if len(fields) > 4 else ""
        services.append(
            {
                "unit": unit,
                "name": unit.removesuffix(".service"),
                "load": load,
                "active": active,
                "sub": sub,
                "description": desc,
                "enabled": enabled_map.get(unit, "unknown"),
            }
        )
    return {"available": True, "services": services}


@router.post("/services/{name}/{action}")
def control_service(name: str, action: str) -> dict:
    check_unit(name)
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail="不支持的操作")
    unit = name if name.endswith(".service") else name + ".service"
    code, out, err = shell.run(["systemctl", action, unit], timeout=60)
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "执行失败")
    _c, active, _e = shell.run(["systemctl", "is-active", unit], timeout=10)
    return {"ok": True, "active": active.strip()}


@router.get("/services/{name}/logs")
def service_logs(name: str, lines: int = 200) -> dict:
    check_unit(name)
    lines = max(20, min(lines, 2000))
    unit = name if name.endswith(".service") else name + ".service"
    code, out, err = shell.run(
        ["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "--output=short-iso"], timeout=40
    )
    return {"ok": code == 0, "logs": out if code == 0 else (err or out)}


@router.get("/processes")
def processes(sort: str = "cpu") -> dict:
    items = []
    for proc in psutil.process_iter(
        ["pid", "name", "username", "status", "cpu_percent", "memory_percent", "memory_info", "cmdline", "create_time"]
    ):
        try:
            info = proc.info
            cmdline = " ".join(info.get("cmdline") or [])[:240]
            mem_info = info.get("memory_info")
            items.append(
                {
                    "pid": info["pid"],
                    "name": (info.get("name") or "")[:40],
                    "user": info.get("username") or "",
                    "status": info.get("status") or "",
                    "cpu": round(info.get("cpu_percent") or 0.0, 1),
                    "mem": round(info.get("memory_percent") or 0.0, 2),
                    "rss": getattr(mem_info, "rss", 0) if mem_info else 0,
                    "cmdline": cmdline,
                    "started": int(info.get("create_time") or 0),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    key = "mem" if sort == "mem" else "cpu"
    items.sort(key=lambda item: item[key], reverse=True)
    return {"processes": items[:80], "total": len(items), "cpu_count": psutil.cpu_count() or 1}


class KillIn(BaseModel):
    pid: int
    force: bool = False


@router.post("/processes/kill")
def kill_process(payload: KillIn) -> dict:
    if payload.pid <= 1:
        raise HTTPException(status_code=400, detail="拒绝结束该进程")
    try:
        proc = psutil.Process(payload.pid)
        name = proc.name()
        proc.kill() if payload.force else proc.terminate()
        try:
            proc.wait(timeout=5)
        except psutil.TimeoutExpired:
            proc.kill()
    except psutil.NoSuchProcess:
        raise HTTPException(status_code=404, detail="进程不存在")
    except psutil.AccessDenied:
        raise HTTPException(status_code=403, detail="权限不足，需以 root 运行面板")
    return {"ok": True, "pid": payload.pid, "name": name}
