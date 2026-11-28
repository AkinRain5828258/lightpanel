"""系统监控接口。"""
from fastapi import APIRouter, Depends

from .. import auth, config, monitor, shell

router = APIRouter(prefix="/api/system", tags=["system"], dependencies=[Depends(auth.require_user)])


@router.get("/status")
def status() -> dict:
    return monitor.snapshot()


@router.get("/panel")
def panel_info() -> dict:
    """面板自身运行参数，供设置页展示。"""
    return {
        "version": config.VERSION,
        "file_root": config.FILE_ROOT,
        "data_dir": str(config.DATA_DIR),
        "session_ttl": config.SESSION_TTL,
        "port": config.PORT,
        "host": config.HOST,
    }


@router.get("/software")
def software() -> dict:
    """返回常见运行环境是否就绪，供前端提示。"""
    checks = {
        "nginx": ["nginx", "-v"],
        "php": ["php", "-v"],
        "mysql": ["mysql", "--version"],
        "certbot": ["certbot", "--version"],
        "ufw": ["ufw", "version"],
        "firewalld": ["firewall-cmd", "--version"],
        "docker": ["docker", "--version"],
    }
    result = {}
    for name, cmd in checks.items():
        if not shell.which(cmd[0]):
            result[name] = {"installed": False, "version": ""}
            continue
        code, out, err = shell.run(cmd, timeout=10)
        text = (out or err).splitlines()[0] if (out or err) else ""
        result[name] = {"installed": code == 0, "version": text}
    return result


@router.get("/reboot-required")
def reboot_required() -> dict:
    """检查是否存在需要重启的标记（Debian/Ubuntu）。"""
    ok = False
    try:
        with open("/var/run/reboot-required", encoding="utf-8") as fh:
            ok = bool(fh.read().strip() or True)
    except OSError:
        ok = False
    return {"required": ok}
