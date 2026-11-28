"""Nginx 助手插件。

接口（全部需要登录面板）：
    GET  /api/p/nginx-tools/status      版本、运行状态、配置检查结果
    GET  /api/p/nginx-tools/sites       站点清单（server_name / listen / root / ssl）
    POST /api/p/nginx-tools/test        执行 nginx -t
    POST /api/p/nginx-tools/reload      先 -t 再 reload（失败不重载）
    GET  /api/p/nginx-tools/certs       证书剩余天数
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from app import auth

router = APIRouter(tags=["nginx-tools"])

ctx = None

FILE_HEADER_RE = re.compile(r"# configuration file (.+):")
LISTEN_RE = re.compile(r"^\s*listen\s+([^;]+);", re.M)
NAME_RE = re.compile(r"^\s*server_name\s+([^;]+);", re.M)
ROOT_RE = re.compile(r"^\s*root\s+([^;]+);", re.M)
SSL_RE = re.compile(r"^\s*ssl_certificate\s+([^;]+);", re.M)


def register(_ctx):
    global ctx
    ctx = _ctx
    ctx.log("Nginx 助手插件已加载")


def _nginx() -> str:
    path = shutil.which("nginx") or "/usr/sbin/nginx"
    if not Path(path).exists() and not shutil.which("nginx"):
        raise HTTPException(501, "未找到 nginx 可执行文件")
    return path


def _dump_config() -> tuple:
    """nginx -T 会把所有配置文本输出到 stdout。"""
    code, out, err = ctx.run(["nginx", "-T"], timeout=30)
    if out:
        return code, out, err
    # nginx -T 在无权限或配置报错时可能不输出正文，退化为直接读配置目录
    chunks = []
    seen = set()
    conf = Path("/etc/nginx/nginx.conf")
    if conf.is_file():
        seen.add(conf.resolve())
        chunks.append("# configuration file %s:\n%s" % (conf, conf.read_text("utf-8", "replace")))
    for folder in ("/etc/nginx/conf.d", "/etc/nginx/sites-enabled", "/etc/nginx/sites-available"):
        directory = Path(folder)
        if not directory.is_dir():
            continue
        for entry in sorted(directory.iterdir()):
            try:
                real = entry.resolve()
            except OSError:
                continue
            if real in seen or not entry.is_file():
                continue
            seen.add(real)
            chunks.append("# configuration file %s:\n%s" % (entry, entry.read_text("utf-8", "replace")))
    if not chunks:
        raise HTTPException(500, "无法读取 nginx 配置：%s" % (err or "退出码 %d" % code))
    return 0, "\n".join(chunks), err


def _server_blocks(text: str) -> list:
    """按 # configuration file 分节，再用大括号配对切出 server 块。"""
    sites = []
    sections = FILE_HEADER_RE.split(text)
    # split 结果：['', path1, body1, path2, body2, ...]
    for i in range(1, len(sections) - 1, 2):
        path = sections[i].strip()
        body = sections[i + 1]
        for block in _find_blocks(body, "server"):
            names = NAME_RE.findall(block)
            listens = LISTEN_RE.findall(block)
            roots = ROOT_RE.findall(block)
            certs = SSL_RE.findall(block)
            if not names and not listens:
                continue
            server_names = " ".join(names).split()
            sites.append(
                {
                    "file": path,
                    "server_name": server_names,
                    "listen": [s.strip() for s in listens],
                    "root": (roots[0].strip() if roots else ""),
                    "ssl": bool(certs),
                    "ssl_certificate": certs[0].strip() if certs else "",
                }
            )
    return sites


def _find_blocks(text: str, keyword: str) -> list:
    blocks = []
    for match in re.finditer(r"\b%s\s*{" % keyword, text):
        depth = 0
        start = match.end() - 1
        for idx in range(start, len(text)):
            char = text[idx]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(text[start: idx + 1])
                    break
    return blocks


@router.get("/status", dependencies=[Depends(auth.require_user)])
def status():
    nginx = _nginx()
    code, version_out, version_err = ctx.run(["nginx", "-v"], timeout=10)
    raw = (version_out or version_err or "").strip()
    match = re.search(r"nginx/(\d+[^ )]*)", raw)
    version = match.group(1) if match else raw
    test_code, test_out, test_err = ctx.run([nginx, "-t"], timeout=15)
    active_code, active_out, _ = ctx.run(["systemctl", "is-active", "nginx"], timeout=10)
    return {
        "binary": nginx,
        "version": version or "未知",
        "running": active_out.strip() == "active",
        "checked_at": int(time.time()),
        "test_ok": test_code == 0,
        "test_output": (test_out + "\n" + test_err).strip(),
    }


@router.get("/sites", dependencies=[Depends(auth.require_user)])
def sites():
    _, text, _ = _dump_config()
    rows = _server_blocks(text)
    rows.sort(key=lambda r: (r["server_name"][0] if r["server_name"] else "", r["file"]))
    return {"count": len(rows), "sites": rows}


@router.post("/test", dependencies=[Depends(auth.require_user)])
def test():
    nginx = _nginx()
    code, out, err = ctx.run([nginx, "-t"], timeout=20)
    return {"ok": code == 0, "code": code, "output": (out + "\n" + err).strip()}


@router.post("/reload", dependencies=[Depends(auth.require_user)])
def reload():
    nginx = _nginx()
    code, out, err = ctx.run([nginx, "-t"], timeout=20)
    if code != 0:
        raise HTTPException(400, "配置检查未通过，已取消重载：%s" % (out + err).strip())
    has_systemd = Path("/run/systemd/system").is_dir() and shutil.which("systemctl")
    if has_systemd:
        code2, out2, err2 = ctx.run(["systemctl", "reload", "nginx"], timeout=30)
    else:
        code2, out2, err2 = ctx.run([nginx, "-s", "reload"], timeout=30)
    if code2 != 0:
        raise HTTPException(500, "重载失败：%s" % (err2 or out2 or "退出码 %d" % code2))
    ctx.log("nginx 配置已重载")
    return {"ok": True, "output": (out2 + err2).strip() or "已重载"}


@router.get("/certs", dependencies=[Depends(auth.require_user)])
def certs():
    paths = []
    live = Path("/etc/letsencrypt/live")
    if live.is_dir():
        for entry in sorted(live.iterdir()):
            candidate = entry / "cert.pem"
            if candidate.is_file():
                paths.append(candidate)
    extra = ctx.get_state("extra_certs", [])
    if isinstance(extra, list):
        for item in extra:
            path = Path(str(item))
            if path.is_file():
                paths.append(path)

    rows = []
    for path in paths[:50]:
        code, out, err = ctx.run(
            ["openssl", "x509", "-in", str(path), "-noout", "-enddate", "-subject"],
            timeout=15,
        )
        row = {"path": str(path), "error": ""}
        if code != 0:
            row["error"] = (err or out or "openssl 执行失败").strip()
            rows.append(row)
            continue
        match = re.search(r"notAfter=([^\n]+)", out)
        subject = re.search(r"subject=([^\n]+)", out)
        row["subject"] = subject.group(1).strip() if subject else ""
        if match:
            stamp = match.group(1).strip()
            try:
                expires = time.mktime(time.strptime(stamp, "%b %d %H:%M:%S %Y %Z"))
                row["expires"] = stamp
                row["days_left"] = int((expires - time.time()) // 86400)
            except ValueError:
                row["error"] = "到期时间解析失败：%s" % stamp
        rows.append(row)

    rows.sort(key=lambda r: r.get("days_left", 9999))
    return {"count": len(rows), "certs": rows, "letsencrypt": str(live)}


def health(_ctx):
    try:
        nginx = shutil.which("nginx") or "/usr/sbin/nginx"
        code, out, err = _ctx.run([nginx, "-t"], timeout=15)
        return {
            "status": "ok" if code == 0 else "error",
            "binary": nginx,
            "test_output": (out + err).strip()[:300],
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": str(exc)}
