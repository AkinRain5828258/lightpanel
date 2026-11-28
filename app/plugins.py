"""LightPanel 插件框架：扫描、加载、启用/禁用、安装与卸载。

插件目录结构：
    plugins/<id>/
        plugin.json     清单（必填）
        plugin.py       入口（可由清单 entry 指定）
        ...             任意附加文件

plugin.json：
    {
      "id": "sample",                 必填，2-32 位小写字母数字 _ -，需与目录名一致
      "name": "示例插件",              必填
      "version": "0.1.0",            必填
      "author": "...",               可选
      "description": "...",          可选
      "entry": "plugin.py",          可选，默认 plugin.py
      "homepage": "https://..."      可选
    }

plugin.py 可导出（全部可选）：
    router        fastapi.APIRouter，挂载到 /api/p/<id> 下
    register(ctx)    模块加载后调用一次，常用来保存 ctx
    on_startup(ctx)  面板启动时调用
    on_shutdown(ctx) 面板关闭时调用
    health(ctx)      返回 dict，供面板「健康检查」按钮展示

ctx 提供：id、meta、base_dir（插件目录）、data_dir（持久化目录）、
         log(msg)、get_state(key, default)、set_state(key, value)、run(cmd, timeout)。
"""
from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from pathlib import Path

from fastapi import APIRouter

from . import config

PLUGIN_ROOT = config.BASE_DIR / "plugins"
STATE_FILE = config.DATA_DIR / "plugins_state.json"
TRASH_DIR = PLUGIN_ROOT / ".trash"

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
MAX_ZIP_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_ENTRIES = 600
LOG_MAX_BYTES = 2 * 1024 * 1024

_lock = threading.RLock()
_loaded: dict = {}
_errors: dict = {}


# --------------------------------------------------------------------------
# 状态文件（记录每个插件是否启用）
# --------------------------------------------------------------------------
def _read_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(STATE_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def _flag_enabled(pid: str, enabled: bool) -> None:
    with _lock:
        state = _read_state()
        entry = state.get(pid) or {}
        entry["enabled"] = bool(enabled)
        entry.setdefault("installed_at", int(time.time()))
        state[pid] = entry
        _write_state(state)


def _is_enabled(pid: str, state: dict) -> bool:
    entry = state.get(pid) or {}
    return bool(entry.get("enabled", True))


# --------------------------------------------------------------------------
# 清单
# --------------------------------------------------------------------------
def _validate_id(pid: str) -> str:
    if not ID_RE.match(pid or ""):
        raise ValueError("插件 id 只能是小写字母、数字、下划线和短横线，长度 2-32")
    return pid


def _read_manifest(pid: str, folder: Path) -> dict:
    path = folder / "plugin.json"
    try:
        with open(path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError("plugin.json 读取失败：%s" % exc)
    if not isinstance(meta, dict):
        raise ValueError("plugin.json 顶层必须是 JSON 对象")
    if str(meta.get("id") or pid) != pid:
        raise ValueError("plugin.json 的 id 必须与目录名一致")
    for key in ("name", "version"):
        if not str(meta.get(key) or "").strip():
            raise ValueError("plugin.json 缺少必填字段：%s" % key)
    return meta


def scan() -> list:
    """扫描磁盘上的插件。返回清单列表，读取失败项带 error 字段。"""
    items = []
    if not PLUGIN_ROOT.is_dir():
        return items
    try:
        entries = sorted(p for p in PLUGIN_ROOT.iterdir() if p.is_dir())
    except OSError:
        return items
    for folder in entries:
        name = folder.name
        if name.startswith(".") or not (folder / "plugin.json").is_file():
            continue
        try:
            _validate_id(name)
            meta = _read_manifest(name, folder)
        except ValueError as exc:
            items.append({"id": name, "name": name, "version": "", "error": str(exc)})
            continue
        items.append(meta)
    return items


# --------------------------------------------------------------------------
# 插件上下文
# --------------------------------------------------------------------------
class Context:
    """传给插件的运行上下文。"""

    def __init__(self, pid: str, meta: dict):
        self.id = pid
        self.meta = meta
        self.base_dir = PLUGIN_ROOT / pid
        self.data_dir = config.DATA_DIR / "plugins" / pid
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.log_path = self.data_dir / "plugin.log"
        self.panel_version = config.VERSION

    def log(self, message, level="info") -> None:
        line = "%s [%s] %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"),
            str(level).upper(),
            message,
        )
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > LOG_MAX_BYTES:
                try:
                    os.replace(str(self.log_path), str(self.log_path) + ".1")
                except OSError:
                    pass
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    def _state_path(self) -> Path:
        return self.data_dir / "state.json"

    def get_state(self, key: str, default=None):
        try:
            with open(self._state_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return default
        if not isinstance(data, dict):
            return default
        return data.get(key, default)

    def set_state(self, key: str, value) -> None:
        data = {}
        try:
            with open(self._state_path(), encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
        data[key] = value
        tmp = str(self._state_path()) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self._state_path())

    def run(self, cmd: list, timeout: int = 30):
        """以面板进程身份执行命令（列表参数，不经 shell）。"""
        from .shell import run

        return run(cmd, timeout=timeout)


# --------------------------------------------------------------------------
# 加载
# --------------------------------------------------------------------------
def _module_name(pid: str) -> str:
    return "lp_plugin_" + pid.replace("-", "_")


def _load_one(app, pid: str, meta: dict) -> None:
    folder = PLUGIN_ROOT / pid
    entry = str(meta.get("entry") or "plugin.py")
    target = (folder / entry).resolve()
    if folder.resolve() not in target.parents:
        raise ValueError("entry 必须位于插件目录内")
    if not target.is_file():
        raise ValueError("入口文件不存在：%s" % entry)

    import importlib.util

    mod_name = _module_name(pid)
    spec = importlib.util.spec_from_file_location(mod_name, str(target))
    if spec is None or spec.loader is None:
        raise ValueError("无法加载入口文件：%s" % entry)
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)

    ctx = Context(pid, meta)
    register = getattr(module, "register", None)
    if callable(register):
        register(ctx)

    router = getattr(module, "router", None)
    if router is not None:
        if not isinstance(router, APIRouter):
            raise TypeError("router 必须是 fastapi.APIRouter 实例")
        app.include_router(router, prefix="/api/p/" + pid)

    _loaded[pid] = {
        "ctx": ctx,
        "module": module,
        "meta": meta,
        "routes": router is not None,
        "loaded_at": int(time.time()),
    }


def load_all(app) -> None:
    """启动时加载所有已启用的插件。单个插件出错不影响其他插件与面板。"""
    try:
        PLUGIN_ROOT.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("[plugins] 无法创建插件目录：%s" % exc)
        return
    state = _read_state()
    for meta in scan():
        pid = meta["id"]
        if meta.get("error"):
            _errors[pid] = meta["error"]
            continue
        if not _is_enabled(pid, state):
            continue
        try:
            with _lock:
                _load_one(app, pid, meta)
        except Exception as exc:  # noqa: BLE001 - 插件异常必须隔离
            detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            _errors[pid] = detail
            print("[plugins] %s 加载失败：%s" % (pid, detail))


def startup_all() -> None:
    for pid, rec in list(_loaded.items()):
        hook = getattr(rec["module"], "on_startup", None)
        if not callable(hook):
            continue
        try:
            hook(rec["ctx"])
        except Exception as exc:  # noqa: BLE001
            rec["ctx"].log("on_startup 出错：%s" % exc, "error")


def shutdown_all() -> None:
    for pid, rec in list(_loaded.items()):
        hook = getattr(rec["module"], "on_shutdown", None)
        if not callable(hook):
            continue
        try:
            hook(rec["ctx"])
        except Exception as exc:  # noqa: BLE001
            rec["ctx"].log("on_shutdown 出错：%s" % exc, "error")


# --------------------------------------------------------------------------
# 描述 / 查询
# --------------------------------------------------------------------------
def describe() -> dict:
    state = _read_state()
    rows = []
    for meta in scan():
        pid = meta["id"]
        rec = _loaded.get(pid)
        rows.append(
            {
                "id": pid,
                "name": meta.get("name") or pid,
                "version": meta.get("version") or "",
                "author": meta.get("author") or "",
                "description": meta.get("description") or "",
                "homepage": meta.get("homepage") or "",
                "page": meta.get("page") or "",
                "entry": meta.get("entry") or "plugin.py",
                "enabled": _is_enabled(pid, state),
                "loaded": rec is not None,
                "has_routes": bool(rec and rec["routes"]),
                "base_url": ("/api/p/" + pid) if (rec and rec["routes"]) else "",
                "error": _errors.get(pid) or meta.get("error") or "",
                "path": str(PLUGIN_ROOT / pid),
            }
        )
    return {
        "plugins": rows,
        "plugin_root": str(PLUGIN_ROOT),
        "data_root": str(config.DATA_DIR / "plugins"),
    }


def _require_existing(pid: str) -> Path:
    _validate_id(pid)
    folder = PLUGIN_ROOT / pid
    if not folder.is_dir():
        raise ValueError("插件不存在：%s" % pid)
    return folder


def read_log(pid: str, lines: int = 300) -> dict:
    folder = _require_existing(pid)
    path = config.DATA_DIR / "plugins" / pid / "plugin.log"
    if not path.is_file():
        return {"log": "", "path": str(path), "exists": False}
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise ValueError("日志读取失败：%s" % exc)
    text = data.decode("utf-8", "replace")
    limit = max(1, min(int(lines or 300), 2000))
    tail = "\n".join(text.splitlines()[-limit:])
    return {"log": tail, "path": str(path), "exists": True, "folder": str(folder)}


def run_health(pid: str) -> dict:
    _require_existing(pid)
    rec = _loaded.get(pid)
    if not rec:
        raise ValueError("插件未加载（可能已禁用，或需要重启面板才生效）")
    hook = getattr(rec["module"], "health", None)
    if not callable(hook):
        return {"supported": False, "message": "该插件没有实现 health() 钩子"}
    try:
        result = hook(rec["ctx"])
    except Exception as exc:  # noqa: BLE001
        rec["ctx"].log("health 检查失败：%s" % exc, "error")
        raise ValueError("health() 抛出异常：%s" % exc)
    return {"supported": True, "result": result}


def set_enabled(pid: str, enabled: bool) -> dict:
    _require_existing(pid)
    _flag_enabled(pid, enabled)
    return {"ok": True, "id": pid, "enabled": bool(enabled), "restart_required": True}


def remove(pid: str) -> dict:
    folder = _require_existing(pid)
    with _lock:
        _loaded.pop(pid, None)
        _errors.pop(pid, None)
        sys.modules.pop(_module_name(pid), None)
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        raise ValueError("删除失败：%s" % exc)
    with _lock:
        state = _read_state()
        state.pop(pid, None)
        _write_state(state)
    return {"ok": True, "id": pid, "restart_required": True}


# --------------------------------------------------------------------------
# 安装（zip）
# --------------------------------------------------------------------------
def _check_members(zf: zipfile.ZipFile) -> list:
    members = zf.infolist()
    if len(members) > MAX_ENTRIES:
        raise ValueError("压缩包文件数量过多（上限 %d）" % MAX_ENTRIES)
    total = 0
    for info in members:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise ValueError("压缩包包含绝对路径：%s" % name)
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise ValueError("压缩包包含越级路径：%s" % name)
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("压缩包包含符号链接，已拒绝：%s" % name)
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise ValueError("压缩包解压后体积过大（上限 50MB）")
    return members


def install_zip(data: bytes, overwrite: bool = False) -> dict:
    if not data:
        raise ValueError("压缩包为空")
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError("压缩包超过 20MB")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 zip 文件")
    with zf:
        members = _check_members(zf)
        manifests = []
        for info in members:
            name = info.filename.replace("\\", "/").rstrip("/")
            if name.endswith("plugin.json"):
                manifests.append(name)
        if len(manifests) != 1:
            raise ValueError("压缩包内必须且只能有一份 plugin.json（当前 %d 份）" % len(manifests))
        manifest_path = manifests[0]
        prefix = manifest_path[: -len("plugin.json")].strip("/")
        if prefix and "/" in prefix:
            raise ValueError("plugin.json 只能位于压缩包根目录或唯一的一级目录内")

        PLUGIN_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = PLUGIN_ROOT / (".install-" + secrets.token_hex(6))
        tmp.mkdir(parents=True, exist_ok=False)
        try:
            for info in members:
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                if prefix:
                    if not name.startswith(prefix + "/"):
                        # 跳过 macOS/Windows 打包产生的无关元数据
                        if name.startswith("__MACOSX/") or name.split("/")[0].startswith("."):
                            continue
                        raise ValueError("压缩包内含多个目录，请只打包一个插件")
                    rel = name[len(prefix) + 1 :]
                else:
                    rel = name
                if not rel or rel.endswith("/"):
                    continue
                dest = (tmp / rel)
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
                except OSError as exc:
                    raise ValueError("写入文件失败：%s（%s）" % (rel, exc))

            with open(tmp / "plugin.json", encoding="utf-8") as fh:
                manifest = json.load(fh)
            if not isinstance(manifest, dict):
                raise ValueError("plugin.json 顶层必须是 JSON 对象")
            pid = _validate_id(str(manifest.get("id") or "").strip())
            for key in ("name", "version"):
                if not str(manifest.get(key) or "").strip():
                    raise ValueError("plugin.json 缺少必填字段：%s" % key)
            entry = str(manifest.get("entry") or "plugin.py")
            entry_path = (tmp / entry).resolve()
            if tmp.resolve() not in entry_path.parents:
                raise ValueError("entry 必须位于插件目录内")
            if not entry_path.is_file():
                raise ValueError("入口文件不存在：%s" % entry)

            dest_dir = PLUGIN_ROOT / pid
            backup = None
            if dest_dir.exists():
                if not overwrite:
                    raise FileExistsError("插件 %s 已存在" % pid)
                TRASH_DIR.mkdir(parents=True, exist_ok=True)
                backup = TRASH_DIR / ("%s-%s" % (pid, time.strftime("%Y%m%d%H%M%S")))
                try:
                    dest_dir.rename(backup)
                except OSError as exc:
                    raise ValueError("备份旧版本失败：%s" % exc)

            try:
                tmp.rename(dest_dir)
            except OSError as exc:
                if backup is not None:
                    try:
                        backup.rename(dest_dir)
                    except OSError:
                        pass
                raise ValueError("安装失败：%s" % exc)
            _cleanup_trash()
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)

    with _lock:
        state = _read_state()
        entry_state = state.get(pid) or {}
        entry_state.setdefault("enabled", True)
        entry_state["installed_at"] = int(time.time())
        state[pid] = entry_state
        _write_state(state)
        _errors.pop(pid, None)

    return {
        "id": pid,
        "name": manifest.get("name"),
        "version": manifest.get("version"),
        "restart_required": True,
    }


def _cleanup_trash(keep: int = 3) -> None:
    if not TRASH_DIR.is_dir():
        return
    try:
        folders = sorted(TRASH_DIR.iterdir(), key=lambda p: p.name)
    except OSError:
        return
    for folder in folders[:-keep] if len(folders) > keep else []:
        shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------------
# 示例插件
# --------------------------------------------------------------------------
SAMPLE_MANIFEST = """{
  "id": "sample",
  "name": "示例插件",
  "version": "0.1.0",
  "author": "LightPanel",
  "description": "演示插件接口、日志与状态持久化的最小样板。",
  "entry": "plugin.py"
}
"""

SAMPLE_PLUGIN = '''"""示例插件：被面板加载后，接口挂在 /api/p/sample 下。"""
from fastapi import APIRouter, Depends

from app import auth

router = APIRouter(tags=["sample"])

# register(ctx) 会把运行上下文注入这里
ctx = None


def register(_ctx):
    global ctx
    ctx = _ctx
    ctx.log("示例插件已加载")


@router.get("/hello", dependencies=[Depends(auth.require_user)])
def hello():
    """浏览器里访问 /api/p/sample/hello 即可看到返回。"""
    count = int(ctx.get_state("hello_count", 0)) + 1
    ctx.set_state("hello_count", count)
    ctx.log("第 %s 次调用 /hello" % count)
    return {"message": "你好，插件已经工作了", "count": count}


def health(_ctx):
    """面板「健康检查」按钮会展示这里的返回值。"""
    return {"status": "ok", "count": _ctx.get_state("hello_count", 0)}
'''

SAMPLE_README = """# 示例插件

把这个压缩包上传到面板「插件」页即可安装，安装后需要重启面板才会加载。

- 接口：`GET /api/p/sample/hello`（需要登录面板）
- 日志：`data/plugins/sample/plugin.log`
- 状态：`data/plugins/sample/state.json`

自己写插件时，把 `plugin.json` 的 `id` 改成你的插件名（小写字母、数字、`_`、`-`），
目录名必须与 id 一致。
"""


def sample_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("sample/plugin.json", SAMPLE_MANIFEST)
        zf.writestr("sample/plugin.py", SAMPLE_PLUGIN)
        zf.writestr("sample/README.md", SAMPLE_README)
    return buf.getvalue()


# --------------------------------------------------------------------------
# 重启
# --------------------------------------------------------------------------
def restart_panel(delay: float = 1.2) -> bool:
    """异步重启面板进程。systemd 环境下走 systemctl restart，否则终止自身进程。"""
    try:
        if Path("/run/systemd/system").is_dir() and shutil.which("systemctl"):
            script = "sleep %.1f; systemctl restart lightpanel" % delay
        else:
            script = "sleep %.1f; kill -TERM %d" % (delay, os.getpid())
        subprocess.Popen(
            ["/bin/sh", "-c", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False
