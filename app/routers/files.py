"""文件管理：浏览、上传、下载、编辑、权限、压缩解压。"""
import os
import shutil
import tarfile
import time
import zipfile
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import auth, config, shell

router = APIRouter(prefix="/api/files", tags=["files"], dependencies=[Depends(auth.require_user)])


def resolve(path: str) -> str:
    shell.safe_relpath(path)
    if not os.path.isabs(path):
        path = os.path.join(config.FILE_ROOT, path)
    resolved = os.path.abspath(os.path.normpath(path))
    if not shell.is_within(config.FILE_ROOT, resolved):
        raise HTTPException(status_code=403, detail="越界的路径")
    return resolved


def mode_str(mode: int) -> str:
    """把 st_mode 转成宝塔风格的 755 / 4755。"""
    return format(mode & 0o7777, "o").rjust(3, "0")


def _entry(name: str, path: str) -> dict:
    full = os.path.join(path, name)
    try:
        stat = os.lstat(full)
        is_link = os.path.islink(full)
        is_dir = os.path.isdir(full) and not is_link
        if is_link:
            is_dir = os.path.isdir(full)
    except OSError as exc:
        return {"name": name, "is_dir": False, "is_link": False, "size": 0, "mtime": 0, "mode": "-", "error": str(exc)}
    return {
        "name": name,
        "is_dir": is_dir,
        "is_link": is_link,
        "size": 0 if is_dir else stat.st_size,
        "mtime": int(stat.st_mtime),
        "mode": mode_str(stat.st_mode),
        "owner": f"{stat.st_uid}:{stat.st_gid}",
    }


@router.get("/list")
def list_dir(path: str = Query(default="")) -> dict:
    target = resolve(path) if path else os.path.abspath(config.FILE_ROOT)
    if not os.path.isdir(target):
        raise HTTPException(status_code=400, detail="不是目录")
    entries = []
    try:
        names = os.listdir(target)
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有权限读取该目录")
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for name in names:
        entries.append(_entry(name, target))
    entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))
    parent = os.path.dirname(target) if target != os.path.abspath(config.FILE_ROOT) else None
    stat = os.stat(target)
    return {
        "path": target,
        "parent": parent,
        "root": config.FILE_ROOT,
        "mode": mode_str(stat.st_mode),
        "entries": entries,
    }


class MkDirIn(BaseModel):
    path: str
    name: str


@router.post("/mkdir")
def make_dir(payload: MkDirIn) -> dict:
    base = resolve(payload.path)
    name = payload.name.strip()
    if not name or "/" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="目录名不合法")
    target = os.path.join(base, name)
    if os.path.exists(target):
        raise HTTPException(status_code=400, detail="同名文件或目录已存在")
    try:
        os.makedirs(target, exist_ok=False)
        os.chmod(target, 0o755)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "path": target}


@router.post("/touch")
def touch(payload: MkDirIn) -> dict:
    base = resolve(payload.path)
    name = payload.name.strip()
    if not name or "/" in name:
        raise HTTPException(status_code=400, detail="文件名不合法")
    target = os.path.join(base, name)
    if os.path.isdir(target):
        raise HTTPException(status_code=400, detail="同名目录已存在")
    try:
        with open(target, "a", encoding="utf-8"):
            pass
        os.utime(target, None)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "path": target}


class RenameIn(BaseModel):
    path: str
    new_path: str


@router.post("/rename")
def rename(payload: RenameIn) -> dict:
    source = resolve(payload.path)
    target = resolve(payload.new_path)
    if source == os.path.abspath(config.FILE_ROOT):
        raise HTTPException(status_code=403, detail="不能重命名根目录")
    if not os.path.exists(source):
        raise HTTPException(status_code=404, detail="源文件不存在")
    if os.path.exists(target):
        raise HTTPException(status_code=400, detail="目标已存在")
    try:
        os.rename(source, target)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "path": target}


class DeleteIn(BaseModel):
    paths: List[str]


@router.post("/delete")
def delete(payload: DeleteIn) -> dict:
    root = os.path.abspath(config.FILE_ROOT)
    targets = [resolve(p) for p in payload.paths]
    if not targets:
        raise HTTPException(status_code=400, detail="未选择要删除的内容")
    for target in targets:
        if target == root:
            raise HTTPException(status_code=403, detail="不能删除根目录")
    deleted = 0
    for target in targets:
        try:
            if os.path.islink(target) or os.path.isfile(target):
                os.unlink(target)
            elif os.path.isdir(target):
                shutil.rmtree(target)
            else:
                continue
            deleted += 1
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"{target}: {exc}")
    return {"ok": True, "deleted": deleted}


class ChmodIn(BaseModel):
    path: str
    mode: str


@router.post("/chmod")
def chmod(payload: ChmodIn) -> dict:
    target = resolve(payload.path)
    mode = payload.mode.strip()
    if not mode.isdigit() or len(mode) not in (3, 4):
        raise HTTPException(status_code=400, detail="权限格式应为 755 或 0755")
    try:
        os.chmod(target, int(mode, 8))
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "mode": mode}


@router.get("/read")
def read_file(path: str = Query(...)) -> dict:
    target = resolve(path)
    if not os.path.isfile(target):
        raise HTTPException(status_code=400, detail="不是普通文件")
    size = os.path.getsize(target)
    if size > config.MAX_EDIT_SIZE:
        raise HTTPException(status_code=400, detail=f"文件超过 {shell.human_size(config.MAX_EDIT_SIZE)}，请下载后编辑")
    try:
        with open(target, "rb") as fh:
            raw = fh.read()
    except PermissionError:
        raise HTTPException(status_code=403, detail="没有读取权限")
    if b"\x00" in raw[:4096]:
        raise HTTPException(status_code=400, detail="二进制文件不支持在线编辑")
    try:
        content = raw.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        content = raw.decode("gbk", errors="replace")
        encoding = "gbk"
    return {"path": target, "content": content, "encoding": encoding, "size": size, "mode": mode_str(os.stat(target).st_mode)}


class WriteIn(BaseModel):
    path: str
    content: str


@router.post("/write")
def write_file(payload: WriteIn) -> dict:
    target = resolve(payload.path)
    if not os.path.isfile(target):
        raise HTTPException(status_code=400, detail="文件不存在")
    tmp = f"{target}.lp-tmp-{int(time.time())}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload.content)
        os.chmod(tmp, os.stat(target).st_mode & 0o7777)
        os.replace(tmp, target)
    except OSError as exc:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "path": target}


@router.get("/download")
def download(path: str = Query(...)):
    target = resolve(path)
    if not os.path.isfile(target):
        raise HTTPException(status_code=400, detail="不是普通文件")
    return FileResponse(target, filename=os.path.basename(target))


@router.post("/upload")
def upload(path: str = Form(...), files: List[UploadFile] = File(...)) -> dict:
    base = resolve(path)
    if not os.path.isdir(base):
        raise HTTPException(status_code=400, detail="目标不是目录")
    saved = []
    for item in files:
        name = os.path.basename(item.filename or "").strip()
        if not name or name in (".", ".."):
            continue
        target = os.path.join(base, name)
        tmp = target + ".lp-part"
        try:
            with open(tmp, "wb") as fh:
                shutil.copyfileobj(item.file, fh, 1024 * 1024)
            os.replace(tmp, target)
            saved.append(name)
        except OSError as exc:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise HTTPException(status_code=400, detail=f"{name}: {exc}")
    return {"ok": True, "files": saved}


class CompressIn(BaseModel):
    paths: List[str]
    target: str
    fmt: str = "tar.gz"


@router.post("/compress")
def compress(payload: CompressIn) -> dict:
    sources = [resolve(p) for p in payload.paths]
    if not sources:
        raise HTTPException(status_code=400, detail="未选择要压缩的内容")
    target = resolve(payload.target)
    if os.path.exists(target):
        raise HTTPException(status_code=400, detail="目标文件已存在")
    fmt = payload.fmt.lower()
    os.makedirs(os.path.dirname(target) or "/", exist_ok=True)
    arc_base = os.path.splitext(os.path.basename(target))[0]
    try:
        if fmt == "zip":
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
                for src in sources:
                    if os.path.isdir(src):
                        for root, _dirs, files in os.walk(src):
                            for f in files:
                                full = os.path.join(root, f)
                                zf.write(full, os.path.join(os.path.basename(src), os.path.relpath(full, src)))
                    else:
                        zf.write(src, os.path.basename(src))
        else:
            with tarfile.open(target, "w:gz") as tf:
                for src in sources:
                    tf.add(src, arcname=os.path.basename(src))
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        if os.path.exists(target):
            os.unlink(target)
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "path": target, "size": os.path.getsize(target), "name": arc_base}


class ExtractIn(BaseModel):
    path: str
    target: str = ""


@router.post("/extract")
def extract(payload: ExtractIn) -> dict:
    source = resolve(payload.path)
    if not os.path.isfile(source):
        raise HTTPException(status_code=400, detail="压缩包不存在")
    target_dir = resolve(payload.target) if payload.target else os.path.dirname(source)
    os.makedirs(target_dir, exist_ok=True)
    name = os.path.basename(source).lower()
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(source) as zf:
                for member in zf.namelist():
                    dest = os.path.abspath(os.path.join(target_dir, member))
                    if not shell.is_within(target_dir, dest):
                        raise HTTPException(status_code=400, detail="压缩包内含越界路径，已拒绝解压")
                zf.extractall(target_dir)
        elif any(name.endswith(ext) for ext in (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
            with tarfile.open(source) as tf:
                for member in tf.getmembers():
                    dest = os.path.abspath(os.path.join(target_dir, member.name))
                    if not shell.is_within(target_dir, dest):
                        raise HTTPException(status_code=400, detail="压缩包内含越界路径，已拒绝解压")
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(target_dir, filter="data")
                else:  # pragma: no cover - 老版本 Python
                    tf.extractall(target_dir)
        else:
            raise HTTPException(status_code=400, detail="暂只支持 zip / tar / tar.gz / tar.bz2 / tar.xz")
    except (tarfile.TarError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=400, detail=f"解压失败：{exc}")
    return {"ok": True, "target": target_dir}
