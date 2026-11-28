"""防火墙：优先适配 ufw，其次 firewalld。"""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, shell

router = APIRouter(prefix="/api/firewall", tags=["firewall"], dependencies=[Depends(auth.require_user)])

PORT_RE = re.compile(r"^\d{1,5}(-\d{1,5})?(/\d{1,5})?(,.*)?$")
SOURCE_RE = re.compile(r"^[0-9a-fA-F:.]+(/\d{1,3})?$")


def backend() -> str:
    if shell.which("ufw"):
        code, out, _ = shell.run(["ufw", "status"], timeout=15)
        if code == 0 or "Status:" in out:
            return "ufw"
    if shell.which("firewall-cmd"):
        return "firewalld"
    return "none"


def ufw_state() -> tuple[bool, str]:
    code, out, err = shell.run(["ufw", "status"], timeout=15)
    if "Status: active" in out:
        return True, ""
    return False, err or out


def parse_ufw() -> list[dict]:
    code, out, err = shell.run(["ufw", "status", "numbered"], timeout=20)
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "读取 ufw 规则失败")
    rules = []
    for line in out.splitlines():
        if not line.startswith("["):
            continue
        number, rest = line.split("]", 1)
        num = number.strip("[").strip()
        parts = re.split(r"\s{2,}", rest.strip())
        if len(parts) < 3:
            continue
        rules.append(
            {
                "num": int(num) if num.isdigit() else 0,
                "to": parts[0].strip(),
                "action": parts[1].strip(),
                "from": parts[2].strip(),
            }
        )
    return rules


def parse_firewalld() -> dict:
    code, out, err = shell.run(["firewall-cmd", "--list-all"], timeout=20)
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "读取 firewalld 配置失败")
    data = {"zone": "", "services": [], "ports": [], "rich": [], "raw": out}
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith("ports:"):
            data["ports"] = stripped.split(":", 1)[1].split()
        elif stripped.startswith("services:"):
            data["services"] = stripped.split(":", 1)[1].split()
        elif stripped.startswith("rich rules:") or stripped.startswith("rich:"):
            rest = stripped.split(":", 1)[1].strip()
            data["rich"] = [rest] if rest else []
    return data


def firewalld_running() -> bool:
    code, out, _ = shell.run(["firewall-cmd", "--state"], timeout=10)
    return code == 0 and "running" in out


@router.get("")
def status() -> dict:
    kind = backend()
    if kind == "none":
        return {
            "backend": "none",
            "available": False,
            "enabled": False,
            "message": "未检测到 ufw 或 firewalld。可安装 ufw（apt install ufw）后使用面板管理防火墙。",
            "rules": [],
        }
    if kind == "ufw":
        enabled, message = ufw_state()
        return {"backend": "ufw", "available": True, "enabled": enabled, "message": message, "rules": parse_ufw() if enabled else []}
    return {
        "backend": "firewalld",
        "available": True,
        "enabled": firewalld_running(),
        "message": "",
        "rules": [],
        "details": parse_firewalld(),
    }


class RuleIn(BaseModel):
    action: str = "allow"
    port: str = ""
    proto: str = "tcp"
    source: str = ""


@router.post("/rule")
def add_rule(payload: RuleIn) -> dict:
    kind = backend()
    if kind == "none":
        raise HTTPException(status_code=400, detail="系统未安装 ufw 或 firewalld")
    if payload.action not in ("allow", "deny", "limit", "reject"):
        raise HTTPException(status_code=400, detail="动作只能是 allow / deny / limit")
    if payload.source and not SOURCE_RE.match(payload.source):
        raise HTTPException(status_code=400, detail="来源地址格式不正确，例如 1.2.3.4 或 10.0.0.0/8")
    if kind == "ufw":
        if payload.source:
            spec = [payload.action, "from", payload.source]
            if payload.port:
                if not PORT_RE.match(payload.port):
                    raise HTTPException(status_code=400, detail="端口格式不正确，例如 80 或 8000:9000")
                spec += ["to", "any", "port", payload.port, "proto", payload.proto if payload.proto in ("tcp", "udp") else "tcp"]
            code, out, err = shell.run(["ufw"] + spec, timeout=30)
        else:
            if not payload.port:
                raise HTTPException(status_code=400, detail="请填写端口，或填写来源地址")
            if not PORT_RE.match(payload.port):
                raise HTTPException(status_code=400, detail="端口格式不正确，例如 80 或 8000:9000")
            target = payload.port if "/" in payload.port else f"{payload.port}/{payload.proto}"
            code, out, err = shell.run(["ufw", payload.action, target], timeout=30)
        if code != 0:
            raise HTTPException(status_code=400, detail=err or out or "添加规则失败")
        return {"ok": True, "message": out}
    # firewalld
    if not payload.port:
        raise HTTPException(status_code=400, detail="firewalld 模式下请填写端口")
    if not re.match(r"^[0-9\-]+/(tcp|udp)$", payload.port):
        raise HTTPException(status_code=400, detail="端口需写成 80/tcp 或 8000-9000/tcp")
    code, out, err = shell.run(
        ["firewall-cmd", "--permanent", f"--add-port={payload.port}"], timeout=30
    )
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "添加规则失败")
    shell.run(["firewall-cmd", "--reload"], timeout=30)
    return {"ok": True, "message": out}


class DeleteIn(BaseModel):
    num: int = 0
    port: str = ""


@router.post("/delete")
def delete_rule(payload: DeleteIn) -> dict:
    kind = backend()
    if kind == "none":
        raise HTTPException(status_code=400, detail="系统未安装防火墙工具")
    if kind == "ufw":
        if payload.num <= 0:
            raise HTTPException(status_code=400, detail="缺少规则编号")
        code, out, err = shell.run(["ufw", "--force", "delete", str(payload.num)], timeout=30)
        if code != 0:
            raise HTTPException(status_code=400, detail=err or out or "删除失败")
        return {"ok": True, "message": out}
    if not payload.port:
        raise HTTPException(status_code=400, detail="请提供要删除的端口")
    code, out, err = shell.run(
        ["firewall-cmd", "--permanent", f"--remove-port={payload.port}"], timeout=30
    )
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "删除失败")
    shell.run(["firewall-cmd", "--reload"], timeout=30)
    return {"ok": True}


class ToggleIn(BaseModel):
    enable: bool


@router.post("/toggle")
def toggle(payload: ToggleIn) -> dict:
    kind = backend()
    if kind == "none":
        raise HTTPException(status_code=400, detail="系统未安装 ufw 或 firewalld")
    if kind == "ufw":
        cmd = ["ufw", "--force", "enable" if payload.enable else "disable"]
        code, out, err = shell.run(cmd, timeout=30)
        if code != 0:
            raise HTTPException(status_code=400, detail=err or out or "操作失败")
        return {"ok": True, "enabled": payload.enable}
    code, out, err = shell.run(
        ["systemctl", "start" if payload.enable else "stop", "firewalld"], timeout=60
    )
    if code != 0:
        raise HTTPException(status_code=400, detail=err or out or "操作失败")
    return {"ok": True, "enabled": payload.enable}
