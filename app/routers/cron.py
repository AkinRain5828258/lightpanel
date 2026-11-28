"""计划任务：写入 /etc/cron.d，天然被 cron 服务接管。"""
import os
import re
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, shell

router = APIRouter(prefix="/api/cron", tags=["cron"], dependencies=[Depends(auth.require_user)])

CRON_DIR = "/etc/cron.d"
PREFIX = "lpanel-"
FIELD_RE = re.compile(r"^[0-9A-Za-z*/,\-]+$")
NAME_RE = re.compile(r"^[\w\u4e00-\u9fa5 .\-]{1,40}$")

PRESETS = {
    "@reboot": "开机启动",
    "*/1 * * * *": "每分钟",
    "*/5 * * * *": "每 5 分钟",
    "*/10 * * * *": "每 10 分钟",
    "*/30 * * * *": "每 30 分钟",
    "0 * * * *": "每小时整点",
    "0 3 * * *": "每天 03:00",
    "0 3 * * 1": "每周一 03:00",
    "0 3 1 * *": "每月 1 日 03:00",
}


def parse_file(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    name = ""
    created = ""
    job = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            if "名称:" in stripped:
                name = stripped.split("名称:", 1)[1].strip()
            elif "创建:" in stripped:
                created = stripped.split("创建:", 1)[1].strip()
            continue
        if stripped:
            job = stripped
    if not job:
        return None
    fields = job.split(None, 6)
    if len(fields) < 3:
        return None
    if fields[0] == "@reboot" or fields[0].startswith("@"):
        schedule = fields[0]
        user = fields[1]
        command = " ".join(fields[2:])
    else:
        if len(fields) < 7:
            return None
        schedule = " ".join(fields[:5])
        user = fields[5]
        command = fields[6]
    return {
        "id": os.path.basename(path)[len(PREFIX):],
        "file": path,
        "name": name or os.path.basename(path),
        "schedule": schedule,
        "user": user,
        "command": command,
        "created": created,
    }


def list_tasks() -> list[dict]:
    tasks = []
    if not os.path.isdir(CRON_DIR):
        return tasks
    for name in sorted(os.listdir(CRON_DIR)):
        if name.startswith(PREFIX):
            task = parse_file(os.path.join(CRON_DIR, name))
            if task:
                tasks.append(task)
    return tasks


def validate(schedule: str, command: str, name: str) -> tuple[str, str, str]:
    schedule = " ".join(schedule.split())
    command = command.strip()
    if not NAME_RE.match(name.strip()):
        raise HTTPException(status_code=400, detail="任务名称不合法（1-40 字）")
    if not command:
        raise HTTPException(status_code=400, detail="执行命令不能为空")
    if len(command) > 2000:
        raise HTTPException(status_code=400, detail="命令过长")
    if "\n" in command or "\r" in command:
        raise HTTPException(status_code=400, detail="命令不能包含换行")
    fields = schedule.split()
    if len(fields) == 1 and fields[0].startswith("@"):
        pass
    elif len(fields) != 5:
        raise HTTPException(status_code=400, detail="时间表达式需要 5 段（分 时 日 月 周）")
    else:
        for field in fields:
            if not FIELD_RE.match(field):
                raise HTTPException(status_code=400, detail=f"时间字段不合法：{field}")
    return schedule, command, name.strip()


def write_task(slug: str, name: str, schedule: str, command: str, created: str = "") -> str:
    if not os.path.isdir(CRON_DIR):
        raise HTTPException(status_code=400, detail="系统未安装 cron（/etc/cron.d 不存在）")
    path = os.path.join(CRON_DIR, PREFIX + slug)
    created = created or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"# LightPanel 计划任务 名称: {name}\n"
        f"# 创建: {created}\n"
        "SHELL=/bin/bash\n"
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
        f"{schedule} root {command}\n"
    )
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(path, 0o644)
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有写入 /etc/cron.d 的权限，请以 root 运行面板")
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return path


class CronIn(BaseModel):
    name: str
    schedule: str
    command: str


@router.get("")
def list_cron() -> dict:
    active = "unknown"
    for service in ("cron", "crond"):
        code, out, _ = shell.run(["systemctl", "is-active", service], timeout=10)
        if out.strip() == "active":
            active = service
            break
        if code == 0:
            active = service
    return {"tasks": list_tasks(), "daemon": active, "presets": PRESETS, "dir": CRON_DIR}


@router.post("")
def create_cron(payload: CronIn) -> dict:
    schedule, command, name = validate(payload.schedule, payload.command, payload.name)
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", name)[:24].strip("-").lower() or "task"
    slug = f"{slug}-{secrets.token_hex(2)}"
    write_task(slug, name, schedule, command)
    return {"ok": True, "id": slug}


@router.put("/{task_id}")
def update_cron(task_id: str, payload: CronIn) -> dict:
    if not re.match(r"^[a-zA-Z0-9\-]{1,40}$", task_id):
        raise HTTPException(status_code=400, detail="任务 ID 不合法")
    path = os.path.join(CRON_DIR, PREFIX + task_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="任务不存在")
    old = parse_file(path) or {}
    schedule, command, name = validate(payload.schedule, payload.command, payload.name)
    write_task(task_id, name, schedule, command, created=old.get("created", ""))
    return {"ok": True}


@router.delete("/{task_id}")
def delete_cron(task_id: str) -> dict:
    if not re.match(r"^[a-zA-Z0-9\-]{1,40}$", task_id):
        raise HTTPException(status_code=400, detail="任务 ID 不合法")
    path = os.path.join(CRON_DIR, PREFIX + task_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        os.unlink(path)
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有删除权限，请以 root 运行面板")
    return {"ok": True}


@router.post("/{task_id}/run")
def run_cron(task_id: str) -> dict:
    if not re.match(r"^[a-zA-Z0-9\-]{1,40}$", task_id):
        raise HTTPException(status_code=400, detail="任务 ID 不合法")
    task = parse_file(os.path.join(CRON_DIR, PREFIX + task_id))
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    code, out, err = shell.run(["bash", "-lc", task["command"]], timeout=90)
    return {"ok": code == 0, "code": code, "output": (out + ("\n" + err if err else "")).strip()[-5000:]}
