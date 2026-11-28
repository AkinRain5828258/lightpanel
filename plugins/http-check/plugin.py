"""站点探活插件。

接口（全部需要登录面板）：
    GET    /api/p/http-check/list            目标及其最近一次结果
    POST   /api/p/http-check/add             {"name","url","expect":200}
    DELETE /api/p/http-check/{tid}           删除目标
    POST   /api/p/http-check/check          立刻检测全部（可传 {"ids":[...]}）
    GET    /api/p/http-check/history/{tid}  最近 15 次历史
"""
from __future__ import annotations

import json
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi import APIRouter, Body, Depends, HTTPException

from app import auth

router = APIRouter(tags=["http-check"])

ctx = None

HISTORY_KEEP = 15
UA = "LightPanel-http-check/0.1"


def register(_ctx):
    global ctx
    ctx = _ctx
    if not isinstance(ctx.get_state("targets"), list):
        ctx.set_state("targets", [])
    if not isinstance(ctx.get_state("history"), dict):
        ctx.set_state("history", {})
    ctx.log("站点探活插件已加载")


def _targets() -> list:
    data = ctx.get_state("targets", [])
    return [t for t in data if isinstance(t, dict) and t.get("url")] if isinstance(data, list) else []


def _save_targets(items: list) -> None:
    ctx.set_state("targets", items)


def _history() -> dict:
    data = ctx.get_state("history", {})
    return data if isinstance(data, dict) else {}


def _cert_days(host: str, port: int = 443) -> tuple:
    """返回 (剩余天数, 到期时间字符串)。拿不到时返回 (None, 错误信息)。"""
    try:
        context = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=8) as sock:
            with context.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
    except (OSError, ssl.SSLError, ValueError) as exc:
        return None, str(exc)
    not_after = cert.get("notAfter") if isinstance(cert, dict) else None
    if not not_after:
        return None, "证书信息为空"
    try:
        expires = time.mktime(time.strptime(not_after, "%b %d %H:%M:%S %Y %Z"))
    except ValueError:
        return None, "到期时间解析失败：%s" % not_after
    return int((expires - time.time()) // 86400), not_after


def _probe(item: dict) -> dict:
    url = str(item.get("url"))
    expect = int(item.get("expect") or 200)
    started = time.time()
    status = 0
    error = ""
    final_url = url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.status
            final_url = resp.geturl()
            resp.read(256)  # 只读一小段，够触发响应即可
    except urllib.error.HTTPError as exc:
        status = exc.code
    except (urllib.error.URLError, OSError, ValueError) as exc:
        error = str(getattr(exc, "reason", exc))
    elapsed = int((time.time() - started) * 1000)

    result = {
        "at": int(time.time()),
        "status": status,
        "ok": status == expect,
        "expect": expect,
        "ms": elapsed,
        "url": final_url,
        "error": error,
    }

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https" and parsed.hostname:
        days, note = _cert_days(parsed.hostname, parsed.port or 443)
        result["cert_days"] = days
        if days is None:
            result["cert_error"] = note
    return result


def _remember(tid: str, result: dict) -> None:
    hist = _history()
    rows = hist.get(tid)
    rows = rows if isinstance(rows, list) else []
    rows.append(result)
    hist[tid] = rows[-HISTORY_KEEP:]
    ctx.set_state("history", hist)


@router.get("/list", dependencies=[Depends(auth.require_user)])
def list_targets():
    hist = _history()
    rows = []
    for item in _targets():
        rows.append({**item, "last": (hist.get(item["id"]) or [None])[-1]})
    return {"count": len(rows), "targets": rows}


@router.post("/add", dependencies=[Depends(auth.require_user)])
def add(payload: dict = Body(...)):
    url = str(payload.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "缺少 url")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(400, "url 必须以 http:// 或 https:// 开头且包含主机名")

    name = str(payload.get("name") or parsed.hostname).strip()[:64]
    try:
        expect = int(payload.get("expect") or 200)
    except (TypeError, ValueError):
        raise HTTPException(400, "expect 必须是整数状态码")

    items = _targets()
    if len(items) >= 50:
        raise HTTPException(400, "最多添加 50 个目标")
    if any(t.get("url") == url for t in items):
        raise HTTPException(409, "该 URL 已在监测列表中")

    item = {"id": secrets.token_hex(4), "name": name, "url": url, "expect": expect,
            "created_at": int(time.time())}
    items.append(item)
    _save_targets(items)
    ctx.log("新增探活目标 %s (%s)" % (name, url))
    return {"ok": True, "target": item}


@router.delete("/{tid}", dependencies=[Depends(auth.require_user)])
def remove(tid: str):
    items = _targets()
    left = [t for t in items if t.get("id") != tid]
    if len(left) == len(items):
        raise HTTPException(404, "目标不存在")
    _save_targets(left)
    hist = _history()
    hist.pop(tid, None)
    ctx.set_state("history", hist)
    return {"ok": True, "id": tid}


@router.post("/check", dependencies=[Depends(auth.require_user)])
def check(payload: dict = Body(default={})):
    items = _targets()
    ids = payload.get("ids") if isinstance(payload, dict) else None
    if isinstance(ids, list) and ids:
        items = [t for t in items if t.get("id") in ids]
    if not items:
        raise HTTPException(400, "没有可检测的目标")

    results = []
    with ThreadPoolExecutor(max_workers=min(5, len(items))) as pool:
        futures = {pool.submit(_probe, item): item for item in items}
        for future in as_completed(futures):
            item = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 - 单个目标异常不能影响其他
                result = {"at": int(time.time()), "status": 0, "ok": False, "ms": 0,
                          "expect": int(item.get("expect") or 200), "url": item.get("url"),
                          "error": "探活异常：%s" % exc}
            _remember(item["id"], result)
            results.append({"id": item["id"], "name": item.get("name"), **result})

    results.sort(key=lambda r: (r["name"] or "", r["id"]))
    bad = [r for r in results if not r["ok"]]
    ctx.log("检测 %d 个目标，异常 %d 个" % (len(results), len(bad)), "warn" if bad else "info")
    return {"checked": len(results), "failed": len(bad), "results": results}


@router.get("/history/{tid}", dependencies=[Depends(auth.require_user)])
def history(tid: str):
    rows = _history().get(tid) or []
    target = next((t for t in _targets() if t.get("id") == tid), None)
    return {"id": tid, "target": target, "history": rows}


def health(_ctx):
    items = _targets()
    hist = _history()
    last = None
    for rows in hist.values():
        if isinstance(rows, list) and rows:
            at = rows[-1].get("at") or 0
            last = max(last or 0, int(at))
    broken = []
    for item in items:
        rows = hist.get(item["id"]) or []
        if rows and not rows[-1].get("ok"):
            broken.append(item.get("name"))
    return {
        "status": "warn" if broken else "ok",
        "targets": len(items),
        "failing": broken,
        "last_check": last,
        "history_keep": HISTORY_KEEP,
        "sample": json.dumps((_history().get(items[0]["id"]) or [])[-1:], ensure_ascii=False) if items else "",
    }
