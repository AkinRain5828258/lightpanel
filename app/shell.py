"""命令执行与路径安全工具。"""
import os
import shutil
import subprocess
from typing import Sequence


def run(cmd: Sequence[str], timeout: int = 30, input_text: str | None = None) -> tuple[int, str, str]:
    """执行命令（不会经过 shell，天然避免注入）。返回 (返回码, 标准输出, 标准错误)。"""
    env = dict(os.environ)
    path = env.get("PATH", "")
    extra = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    env["PATH"] = path + ":" + extra if path else extra
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", "C.UTF-8")
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            input=input_text,
            env=env,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"命令不存在：{cmd[0]}"
    except PermissionError:
        return 126, "", f"权限不足：{cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"命令执行超时（{timeout}s）"
    except OSError as exc:  # pragma: no cover
        return 125, "", str(exc)


def which(name: str) -> str | None:
    return shutil.which(name)


def shell_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def safe_relpath(path: str) -> str:
    """拒绝空字节、换行等异常字符。"""
    if not path or "\x00" in path or "\n" in path or "\r" in path:
        raise ValueError("路径不合法")
    return path


def is_within(root: str, target: str) -> bool:
    root = os.path.abspath(root)
    target = os.path.abspath(target)
    if target == root:
        return True
    return target.startswith(root.rstrip("/") + os.sep)
