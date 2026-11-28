"""IP 审计与封禁插件（LightPanel）。

记录每个访问面板的 IP、时间、请求路径、状态码、UA，并支持：
  * 白名单（永不封禁）
  * 手动封禁（可设时长，默认 1 小时；0 表示永久）
  * 自动封禁（单位时间请求次数超阈值即临时封禁）
  * 两级拦截：
      1) 应用层（默认，立即生效）：插件在面板 ASGI 栈最外层插入一层轻量中间件，
         命中规则的 IP 直接拿到 403，不进入面板任何路由；
      2) 防火墙（可选）：同时写一条 iptables 规则，只封本面板端口。

设计说明：LightPanel 的插件框架只提供 router + 若干钩子，没有中间件注册入口，
所以这里在 on_startup 里把面板已有的 middleware_stack 包一层。面板升级若改动
该结构，health 会返回 middleware=false，此时记录/拦截会退化，插件仍可用 router。

接口（除 /ui 外全部返回 JSON，均需登录面板）：
    GET  /api/p/ip-guard/ui            本插件的管理页面
    GET  /api/p/ip-guard/stats         总览
    GET  /api/p/ip-guard/ips           访问过的 IP 列表
    GET  /api/p/ip-guard/events        最近的请求明细
    GET  /api/p/ip-guard/rules         封禁/白名单规则
    POST /api/p/ip-guard/block         封禁一个 IP
    POST /api/p/ip-guard/unblock       解封
    POST /api/p/ip-guard/allow         加入白名单
    POST /api/p/ip-guard/unallow       移出白名单
    POST /api/p/ip-guard/settings      修改设置
    POST /api/p/ip-guard/clear         清空访问记录
    POST /api/p/ip-guard/unblock-all   解封全部
    GET  /api/p/ip-guard/export.csv    导出访问汇总
"""
from __future__ import annotations

import csv
import html
import io
import ipaddress
import json
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app import auth, config

router = APIRouter(tags=["ip-guard"])

ctx = None
store = None

DEFAULT_SETTINGS = {
    "auto_ban_enabled": True,
    "auto_ban_threshold": 150,   # 窗口内请求数
    "auto_ban_window": 60,       # 窗口秒数
    "auto_ban_seconds": 900,     # 自动封禁时长
    "record_static": False,      # 是否记录 /static 资源请求
    "retention_days": 30,        # 明细保留天数
    "hard_block_default": False, # 手动封禁时默认是否同时写 iptables
}

SETTINGS_LIMITS = {
    "auto_ban_threshold": (10, 5000),
    "auto_ban_window": (10, 3600),
    "auto_ban_seconds": (60, 86400 * 7),
    "retention_days": (1, 365),
}

EVENT_KEEP = 12000  # 明细表最多保留的行数
STATIC_PREFIXES = ("/static/", "/favicon.ico")


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _now() -> float:
    return time.time()


def _fmt(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _clean_ip(value: str) -> str:
    raw = str(value or "").strip()
    if raw.startswith("[") and "]" in raw:  # [::1]:1234
        raw = raw[1:raw.index("]")]
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        raise HTTPException(400, "IP 格式不正确：%s" % (raw[:40] or "空"))


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def _is_private(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return bool(addr.is_private or addr.is_loopback or addr.is_link_local)


def _conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


# --------------------------------------------------------------------------
# 存储 + 后台采集线程
# --------------------------------------------------------------------------
class Store:
    def __init__(self, db_path: Path, settings: Dict[str, Any], context):
        self.path = db_path
        self.ctx = context
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings.update({k: v for k, v in (settings or {}).items() if k in DEFAULT_SETTINGS})
        self.q: "queue.SimpleQueue" = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.rules: Dict[str, Dict[str, Any]] = {}
        self.agg: Dict[str, List[Any]] = {}
        self.events: List[Tuple] = []
        self.win: Dict[str, List[int]] = {}
        self.stop = threading.Event()
        self.ready = False
        self.thread: Optional[threading.Thread] = None
        self._last_prune = 0.0

    # ---- 生命周期 -------------------------------------------------------
    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="ip-guard-writer", daemon=True)
        self.thread.start()

    def shutdown(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _loop(self) -> None:
        db = _conn(self.path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        self._create_tables(db)
        self._refresh_rules(db)
        self._apply_all_hard()
        self.ready = True
        self.ctx.log("IP 审计采集已启动：%s" % self.path)
        last_flush = last_rules = _now()
        while not self.stop.is_set():
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                item = None
            if item is not None:
                self._buffer(item)
            now = _now()
            if now - last_flush >= 1.5:
                self._flush(db)
                last_flush = now
            if now - last_rules >= 3:
                self._expire(db, now)
                self._refresh_rules(db)
                last_rules = now
            if now - self._last_prune >= 1800:
                self._prune(db)
                self._last_prune = now
        self._flush(db)
        db.close()

    def _create_tables(self, db: sqlite3.Connection) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS ips(
                ip TEXT PRIMARY KEY,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0,
                last_path TEXT DEFAULT '',
                last_status INTEGER DEFAULT 0,
                last_method TEXT DEFAULT '',
                last_ua TEXT DEFAULT ''
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                ts INTEGER NOT NULL,
                method TEXT DEFAULT '',
                path TEXT DEFAULT '',
                status INTEGER DEFAULT 0,
                ua TEXT DEFAULT '',
                blocked INTEGER DEFAULT 0
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_events_ip ON events(ip, ts)")
        db.execute(
            """CREATE TABLE IF NOT EXISTS rules(
                ip TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                note TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                expires_at INTEGER DEFAULT 0,
                hard INTEGER DEFAULT 0
            )"""
        )
        db.commit()

    # ---- 写入 -----------------------------------------------------------
    def record(self, ip: str, method: str, path: str, status: int, ua: str, blocked: bool) -> None:
        if not ip or ip == "unknown":
            return
        if not self.settings.get("record_static") and path.startswith(STATIC_PREFIXES):
            return
        try:
            self.q.put_nowait((ip, int(_now()), method[:10], path[:300], int(status), ua[:200], 1 if blocked else 0))
        except Exception:  # pragma: no cover
            pass

    def _buffer(self, item: Tuple) -> None:
        ip, ts, method, path, status, ua, blocked = item
        with self.lock:
            a = self.agg.get(ip)
            if a is None:
                self.agg[ip] = [ts, ts, 1, path, status, method, ua]
            else:
                a[1] = ts
                a[2] += 1
                a[3] = path
                a[4] = status
                a[5] = method
                a[6] = ua
            if len(self.events) < 5000:
                self.events.append(item)
        self._maybe_auto_ban(ip, ts, path, blocked)

    def _flush(self, db: sqlite3.Connection) -> None:
        with self.lock:
            agg = self.agg
            self.agg = {}
            events = self.events
            self.events = []
        if not agg and not events:
            return
        try:
            for ip, a in agg.items():
                first, last, hits, path, status, method, ua = a
                db.execute(
                    "INSERT OR IGNORE INTO ips(ip, first_seen, last_seen, hits, last_path, last_status, last_method, last_ua) "
                    "VALUES(?,?,?,0,'',0,'','')",
                    (ip, first, last),
                )
                db.execute(
                    "UPDATE ips SET last_seen=?, hits=hits+?, last_path=?, last_status=?, last_method=?, last_ua=? WHERE ip=?",
                    (last, hits, path, status, method, ua, ip),
                )
            for ev in events:
                db.execute(
                    "INSERT INTO events(ip, ts, method, path, status, ua, blocked) VALUES(?,?,?,?,?,?,?)",
                    ev,
                )
            db.commit()
        except sqlite3.Error as exc:  # pragma: no cover
            self.ctx.log("写入访问记录失败：%s" % exc, "warn")
            try:
                db.rollback()
            except Exception:
                pass

    # ---- 规则 -----------------------------------------------------------
    def _refresh_rules(self, db: sqlite3.Connection) -> None:
        try:
            rows = db.execute("SELECT * FROM rules").fetchall()
        except sqlite3.Error:
            return
        fresh: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            fresh[row["ip"]] = {
                "ip": row["ip"],
                "kind": row["kind"],
                "note": row["note"] or "",
                "created_at": row["created_at"] or 0,
                "expires_at": row["expires_at"] or 0,
                "hard": int(row["hard"] or 0),
            }
        with self.lock:
            self.rules = fresh

    def check(self, ip: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            rule = self.rules.get(ip)
        if not rule:
            return None
        if rule["kind"] == "allow":
            return None
        if rule["expires_at"] and rule["expires_at"] <= _now():
            return None
        return rule

    def blocked_ips(self) -> List[str]:
        with self.lock:
            return [ip for ip, r in self.rules.items() if r["kind"] == "block"]

    def add_rule(self, db_op, ip: str, kind: str, note: str, seconds: int, hard: int) -> Dict[str, Any]:
        created = int(_now())
        expires = created + seconds if seconds else 0
        db_op.execute(
            "INSERT OR REPLACE INTO rules(ip, kind, note, created_at, expires_at, hard) VALUES(?,?,?,?,?,?)",
            (ip, kind, note[:120], created, expires, 1 if hard else 0),
        )
        db_op.commit()
        rule = {"ip": ip, "kind": kind, "note": note[:120], "created_at": created, "expires_at": expires, "hard": 1 if hard else 0}
        with self.lock:
            self.rules[ip] = rule
        return rule

    def remove_rule(self, db_op, ip: str) -> None:
        db_op.execute("DELETE FROM rules WHERE ip=?", (ip,))
        db_op.commit()
        with self.lock:
            self.rules.pop(ip, None)

    def _expire(self, db: sqlite3.Connection, now: float) -> None:
        with self.lock:
            due = [ip for ip, r in self.rules.items() if r["expires_at"] and r["expires_at"] <= now]
        for ip in due:
            try:
                rule = self.rules.get(ip) or {}
                db.execute("DELETE FROM rules WHERE ip=? AND expires_at>0 AND expires_at<=?", (ip, int(now)))
                db.commit()
                with self.lock:
                    self.rules.pop(ip, None)
                if rule.get("hard"):
                    self._ipt(ip, False)
                self.ctx.log("封禁到期自动解除：%s" % ip)
            except sqlite3.Error:
                continue

    # ---- 自动封禁 -------------------------------------------------------
    def _maybe_auto_ban(self, ip: str, ts: int, path: str, blocked: int) -> None:
        if blocked or not self.settings.get("auto_ban_enabled"):
            return
        if _is_loopback(ip) or path.startswith(STATIC_PREFIXES):
            return
        window = int(self.settings["auto_ban_window"])
        threshold = int(self.settings["auto_ban_threshold"])
        with self.lock:
            r = self.rules.get(ip)
            st = self.win.get(ip)
        if r and (r["kind"] == "allow" or r["kind"] == "block"):
            return
        if st is None or ts - st[0] > window:
            st = [ts, 0]
            with self.lock:
                self.win[ip] = st
        st[1] += 1
        if st[1] < threshold:
            return
        with self.lock:
            self.win.pop(ip, None)
        try:
            db = _conn(self.path)
            self.add_rule(db, ip, "block", "自动封禁：%d 秒内 %d 次请求" % (window, threshold),
                          int(self.settings["auto_ban_seconds"]), 0)
            db.close()
            self.ctx.log("自动封禁 %s（%d 秒内 %d 次请求）" % (ip, window, threshold), "warn")
        except sqlite3.Error as exc:  # pragma: no cover
            self.ctx.log("自动封禁失败：%s" % exc, "warn")

    # ---- 防火墙 ---------------------------------------------------------
    def _ipt(self, ip: str, add: bool) -> bool:
        if ctx is None:
            return False
        tool = "ip6tables" if ":" in ip else "iptables"
        if not self._has_binary(tool):
            self.ctx.log("系统没有 %s，跳过防火墙操作" % tool, "warn")
            return False
        port = str(getattr(config, "PORT", 8899))
        base = ["-p", "tcp", "--dport", port, "-s", ip, "-j", "DROP"]
        code, _, _ = ctx.run([tool, "-C", "INPUT"] + base, timeout=10)
        exists = code == 0
        if add and not exists:
            code, out, err = ctx.run([tool, "-I", "INPUT", "1"] + base, timeout=10)
            if code != 0:
                self.ctx.log("iptables 添加失败：%s" % (err or out), "warn")
                return False
            self.ctx.log("已写入防火墙规则：DROP %s -> :%s" % (ip, port), "warn")
            return True
        if not add and exists:
            code, out, err = ctx.run([tool, "-D", "INPUT"] + base, timeout=10)
            if code != 0:
                self.ctx.log("iptables 删除失败：%s" % (err or out), "warn")
                return False
            return True
        return True

    @staticmethod
    def _has_binary(name: str) -> bool:
        for base in ("/usr/sbin", "/sbin", "/usr/bin", "/bin", "/usr/local/sbin"):
            if os.path.exists(os.path.join(base, name)):
                return True
        return False

    def _apply_all_hard(self) -> None:
        with self.lock:
            rules = [r for r in self.rules.values() if r["kind"] == "block" and r["hard"]]
        for r in rules:
            if r["expires_at"] and r["expires_at"] <= _now():
                continue
            self._ipt(r["ip"], True)

    # ---- 清理 -----------------------------------------------------------
    def _prune(self, db: sqlite3.Connection) -> None:
        try:
            keep = int(self.settings["retention_days"]) * 86400
            db.execute("DELETE FROM events WHERE ts < ?", (int(_now() - keep),))
            row = db.execute("SELECT MAX(id) AS m FROM events").fetchone()
            if row and row["m"] and row["m"] > EVENT_KEEP:
                db.execute("DELETE FROM events WHERE id <= ?", (row["m"] - EVENT_KEEP,))
            db.execute("DELETE FROM ips WHERE last_seen < ?", (int(_now() - keep * 2),))
            db.commit()
        except sqlite3.Error:
            pass


# --------------------------------------------------------------------------
# 请求中间件
# --------------------------------------------------------------------------
def _client_ip(scope: Dict[str, Any]) -> str:
    client = scope.get("client") or ("", 0)
    ip = str(client[0] or "") if client else ""
    headers = dict(scope.get("headers") or [])
    xff = headers.get(b"x-forwarded-for", b"").decode("latin-1").split(",")[0].strip()
    if (not ip or ip in ("127.0.0.1", "::1")) and xff:
        try:
            return str(ipaddress.ip_address(xff))
        except ValueError:
            pass
    return ip or "unknown"


def _blocked_response(rule: Dict[str, Any], path: str) -> Response:
    if rule.get("expires_at"):
        until = "解封时间 %s" % _fmt(rule["expires_at"])
    else:
        until = "永久封禁"
    detail = "该 IP 已被面板封禁（%s）" % until
    if rule.get("note"):
        detail += "；备注：%s" % rule["note"]
    headers = {"X-Content-Type-Options": "nosniff", "Retry-After": "3600"}
    if path.startswith("/api/"):
        return JSONResponse({"detail": detail, "blocked": True}, status_code=403, headers=headers)
    body = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<title>访问已被拒绝</title><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<style>body{font:15px/1.7 system-ui,-apple-system,'Segoe UI',sans-serif;background:#f6f7f9;"
        "color:#1f2328;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
        ".box{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:28px 30px;max-width:460px;"
        "box-shadow:0 6px 24px rgba(15,23,42,.06)}h1{font-size:18px;margin:0 0 10px}"
        "p{margin:0;color:#57606a}</style></head><body><div class=\"box\">"
        "<h1>访问已被拒绝</h1><p>%s</p></div></body></html>"
    ) % html.escape(detail)
    return HTMLResponse(body, status_code=403, headers=headers)


def attach_middleware(context, storage: Store) -> bool:
    try:
        from app.main import app as panel_app
    except Exception as exc:  # pragma: no cover
        context.log("无法导入面板 app，跳过采集中间件：%s" % exc, "warn")
        return False
    if getattr(panel_app, "_ip_guard_attached", False):
        return True
    inner = panel_app.middleware_stack
    if inner is None:  # pragma: no cover
        context.log("面板中间件栈尚未构建，无法挂载采集器", "warn")
        return False

    async def ip_guard(scope, receive, send):
        if scope.get("type") != "http":
            return await inner(scope, receive, send)
        path = str(scope.get("path") or "")
        ip = _client_ip(scope)
        rule = storage.check(ip)
        if rule:
            storage.record(ip, str(scope.get("method") or ""), path, 403, "", True)
            return await _blocked_response(rule, path)(scope, receive, send)
        state = {"status": 500}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                state["status"] = int(message.get("status") or 0)
            await send(message)

        try:
            await inner(scope, receive, send_wrapper)
        except Exception:
            storage.record(ip, str(scope.get("method") or ""), path, 500, "", False)
            raise
        storage.record(ip, str(scope.get("method") or ""), path, state["status"], "", False)

    panel_app.middleware_stack = ip_guard
    panel_app._ip_guard_attached = True
    context.log("已挂载访问采集中间件")
    return True


# --------------------------------------------------------------------------
# 钩子
# --------------------------------------------------------------------------
def register(_ctx) -> None:
    global ctx, store
    ctx = _ctx
    saved = _ctx.get_state("settings", {}) or {}
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(saved, dict):
        settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
    store = Store(_ctx.data_dir / "ip_guard.db", settings, _ctx)
    store.start()
    _ctx.log("IP 审计与封禁插件已加载")


def on_startup(_ctx) -> None:
    if store is not None:
        attach_middleware(_ctx, store)
        _write_unblock_helper(_ctx, getattr(config, "PORT", 8899))


HELPER = """#!/bin/bash
# 由 ip-guard 插件生成：清掉本插件写进面板端口的 DROP 规则（被锁在面板外时用）
# 用法：sudo bash unblock-all.sh [端口]
PORT="${1:-%(port)s}"
for T in iptables ip6tables; do
  command -v "$T" >/dev/null 2>&1 || continue
  while IFS= read -r line; do
    [[ "$line" == *"DROP"* && "$line" == *"--dport $PORT"* ]] || continue
    args=${line#-A INPUT }
    # shellcheck disable=SC2086
    if $T -D INPUT $args 2>/dev/null; then
      echo "removed: $line"
    fi
  done < <($T -S INPUT 2>/dev/null)
done
echo "done."
"""


def _write_unblock_helper(context, port) -> None:
    """在被锁在面板外时，用 SSH 跑这个脚本清掉防火墙封禁。"""
    try:
        path = context.data_dir / "unblock-all.sh"
        path.write_text(HELPER % {"port": port}, encoding="utf-8")
        os.chmod(path, 0o755)
    except OSError as exc:  # pragma: no cover
        context.log("写入解锁脚本失败：%s" % exc, "warn")


def on_shutdown(_ctx) -> None:
    if store is not None:
        store.shutdown()


def health(_ctx) -> Dict[str, Any]:
    from app.main import app as panel_app

    attached = bool(getattr(panel_app, "_ip_guard_attached", False))
    result: Dict[str, Any] = {
        "status": "ok" if (store and store.ready and attached) else "warn",
        "middleware": attached,
        "db": str(store.path) if store else "",
        "rules": len(store.rules) if store else 0,
        "iptables": "iptables" if Store._has_binary("iptables") else "不可用",
        "panel_port": getattr(config, "PORT", 8899),
    }
    if store:
        try:
            conn = _conn(store.path)
            result["ips"] = conn.execute("SELECT COUNT(*) AS c FROM ips").fetchone()["c"]
            result["events"] = conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
            conn.close()
        except sqlite3.Error:
            pass
    return result


# --------------------------------------------------------------------------
# 接口
# ------------------------------------------------------------------
def _need_store() -> Store:
    if store is None:
        raise HTTPException(503, "插件尚未就绪，请重启面板后再试")
    return store


@router.get("/", include_in_schema=False)
def index() -> Response:
    return RedirectResponse("/api/p/ip-guard/ui")


@router.get("/ui", include_in_schema=False, dependencies=[Depends(auth.require_user)])
def ui_page() -> FileResponse:
    page = Path(__file__).resolve().parent / "ui.html"
    if not page.exists():
        raise HTTPException(500, "ui.html 缺失，请重新安装插件")
    return FileResponse(page, media_type="text/html; charset=utf-8")


@router.get("/stats", dependencies=[Depends(auth.require_user)])
def stats(request: Request) -> Dict[str, Any]:
    s = _need_store()
    conn = _conn(s.path)
    try:
        ips = conn.execute("SELECT COUNT(*) AS c FROM ips").fetchone()["c"]
        hits = conn.execute("SELECT COALESCE(SUM(hits),0) AS c FROM ips").fetchone()["c"]
        today = conn.execute("SELECT COUNT(*) AS c FROM events WHERE ts >= ?", (int(_now()) - 86400,)).fetchone()["c"]
        blocks = conn.execute(
            "SELECT ip, note, expires_at FROM rules WHERE kind='block' ORDER BY created_at DESC"
        ).fetchall()
        allows = conn.execute("SELECT ip, note FROM rules WHERE kind='allow' ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()
    return {
        "ok": True,
        "my_ip": auth.client_ip(request),
        "ips": ips,
        "hits": hits,
        "events_24h": today,
        "blocked": [{"ip": r["ip"], "note": r["note"], "expires_at": r["expires_at"]} for r in blocks],
        "allowed": [{"ip": r["ip"], "note": r["note"]} for r in allows],
        "settings": dict(s.settings),
        "server_time": int(_now()),
    }


@router.get("/ips", dependencies=[Depends(auth.require_user)])
def list_ips(
    q: str = Query("", max_length=64),
    limit: int = Query(200, ge=1, le=1000),
    only: str = Query("", max_length=16),
) -> Dict[str, Any]:
    s = _need_store()
    conn = _conn(s.path)
    try:
        rows = conn.execute(
            "SELECT * FROM ips ORDER BY last_seen DESC LIMIT ?", (limit if not q else 5000,)
        ).fetchall()
    finally:
        conn.close()
    with s.lock:
        rules = dict(s.rules)
    out = []
    for row in rows:
        ip = row["ip"]
        rule = rules.get(ip)
        expired = bool(rule and rule["expires_at"] and rule["expires_at"] <= _now())
        if rule and expired:
            rule = None
        if q and q not in ip and q not in (row["last_path"] or ""):
            continue
        if only == "blocked" and not (rule and rule["kind"] == "block"):
            continue
        if only == "allowed" and not (rule and rule["kind"] == "allow"):
            continue
        item = {
            "ip": ip,
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "hits": row["hits"],
            "last_path": row["last_path"],
            "last_status": row["last_status"],
            "last_method": row["last_method"],
            "last_ua": row["last_ua"],
            "private": _is_private(ip),
            "state": "allow" if (rule and rule["kind"] == "allow") else ("block" if rule else "normal"),
            "note": (rule or {}).get("note", ""),
            "expires_at": (rule or {}).get("expires_at", 0),
            "hard": bool((rule or {}).get("hard")),
        }
        out.append(item)
        if len(out) >= limit:
            break
    return {"ok": True, "count": len(out), "total": len(rows), "items": out}


@router.get("/events", dependencies=[Depends(auth.require_user)])
def list_events(
    ip: str = Query("", max_length=64),
    limit: int = Query(60, ge=1, le=500),
) -> Dict[str, Any]:
    s = _need_store()
    conn = _conn(s.path)
    try:
        if ip:
            rows = conn.execute(
                "SELECT * FROM events WHERE ip=? ORDER BY id DESC LIMIT ?", (ip, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    items = [
        {
            "ip": r["ip"],
            "ts": r["ts"],
            "method": r["method"],
            "path": r["path"],
            "status": r["status"],
            "ua": r["ua"],
            "blocked": bool(r["blocked"]),
        }
        for r in rows
    ]
    return {"ok": True, "count": len(items), "items": items}


@router.get("/rules", dependencies=[Depends(auth.require_user)])
def list_rules() -> Dict[str, Any]:
    s = _need_store()
    with s.lock:
        rules = list(s.rules.values())
    rules.sort(key=lambda r: r["created_at"], reverse=True)
    return {"ok": True, "count": len(rules), "items": rules}


@router.post("/block", dependencies=[Depends(auth.require_user)])
def block(request: Request, payload: dict = Body(...)) -> Dict[str, Any]:
    s = _need_store()
    ip = _clean_ip(payload.get("ip"))
    if _is_loopback(ip):
        raise HTTPException(400, "不能封禁本机回环地址")
    minutes = payload.get("minutes", 60)
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        raise HTTPException(400, "minutes 必须是整数（0 表示永久）")
    if minutes < 0 or minutes > 525600:
        raise HTTPException(400, "时长范围 0~525600 分钟")
    note = str(payload.get("note") or "")[:120]
    hard = bool(payload.get("hard"))
    confirm_self = bool(payload.get("confirm_self"))
    requester = auth.client_ip(request)
    with s.lock:
        current = s.rules.get(ip) or {}
    if current.get("kind") == "allow":
        raise HTTPException(400, "该 IP 已在白名单里，请先移出白名单再封禁")
    if ip == requester and not confirm_self:
        raise HTTPException(
            400,
            "这是你当前使用的 IP，封禁后你会立刻失去面板访问。确需如此，请勾选「我知道会锁死自己」。",
        )
    seconds = minutes * 60
    conn = _conn(s.path)
    try:
        rule = s.add_rule(conn, ip, "block", note, seconds, 1 if hard else 0)
    finally:
        conn.close()
    result = {"ok": True, "rule": rule, "hard": False, "message": "已封禁 %s" % ip}
    if hard:
        result["hard"] = s._ipt(ip, True)
        if not result["hard"]:
            result["message"] += "（应用层已拦截，但防火墙规则写入失败，见插件日志）"
    s.ctx.log("封禁 IP %s，时长 %s 分钟，硬拦截=%s" % (ip, minutes or "永久", hard), "warn")
    return result


@router.post("/unblock", dependencies=[Depends(auth.require_user)])
def unblock(payload: dict = Body(...)) -> Dict[str, Any]:
    s = _need_store()
    ip = _clean_ip(payload.get("ip"))
    with s.lock:
        rule = s.rules.get(ip) or {}
    conn = _conn(s.path)
    try:
        s.remove_rule(conn, ip)
    finally:
        conn.close()
    hard_removed = False
    if rule.get("hard"):
        hard_removed = s._ipt(ip, False)
    s.ctx.log("解除封禁 %s" % ip)
    return {"ok": True, "ip": ip, "hard_removed": hard_removed}


@router.post("/allow", dependencies=[Depends(auth.require_user)])
def allow(payload: dict = Body(...)) -> Dict[str, Any]:
    s = _need_store()
    ip = _clean_ip(payload.get("ip"))
    note = str(payload.get("note") or "白名单")[:120]
    with s.lock:
        rule = s.rules.get(ip) or {}
    conn = _conn(s.path)
    try:
        r = s.add_rule(conn, ip, "allow", note, 0, 0)
    finally:
        conn.close()
    if rule.get("hard"):
        s._ipt(ip, False)
    s.ctx.log("加入白名单 %s" % ip)
    return {"ok": True, "rule": r}


@router.post("/unallow", dependencies=[Depends(auth.require_user)])
def unallow(payload: dict = Body(...)) -> Dict[str, Any]:
    s = _need_store()
    ip = _clean_ip(payload.get("ip"))
    conn = _conn(s.path)
    try:
        s.remove_rule(conn, ip)
    finally:
        conn.close()
    return {"ok": True, "ip": ip}


@router.post("/settings", dependencies=[Depends(auth.require_user)])
def update_settings(payload: dict = Body(...)) -> Dict[str, Any]:
    s = _need_store()
    changes: Dict[str, Any] = {}
    for key, value in payload.items():
        if key not in DEFAULT_SETTINGS:
            continue
        limits = SETTINGS_LIMITS.get(key)
        if limits:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise HTTPException(400, "%s 必须是整数" % key)
            if not limits[0] <= value <= limits[1]:
                raise HTTPException(400, "%s 取值范围 %d~%d" % (key, limits[0], limits[1]))
        else:
            value = bool(value)
        changes[key] = value
    if not changes:
        raise HTTPException(400, "没有可更新的字段")
    with s.lock:
        s.settings.update(changes)
        snapshot = dict(s.settings)
    ctx.set_state("settings", snapshot)
    s.ctx.log("更新设置：%s" % json.dumps(changes, ensure_ascii=False))
    return {"ok": True, "settings": snapshot}


@router.post("/clear", dependencies=[Depends(auth.require_user)])
def clear_records(payload: dict = Body(default={})) -> Dict[str, Any]:
    s = _need_store()
    if not payload.get("confirm"):
        raise HTTPException(400, "需要 confirm=true 确认清空访问记录")
    conn = _conn(s.path)
    try:
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM ips")
        conn.commit()
    finally:
        conn.close()
    s.ctx.log("已清空访问记录", "warn")
    return {"ok": True, "message": "访问记录已清空，封禁规则保留"}


@router.post("/unblock-all", dependencies=[Depends(auth.require_user)])
def unblock_all() -> Dict[str, Any]:
    s = _need_store()
    with s.lock:
        hard_ips = [ip for ip, r in s.rules.items() if r["kind"] == "block" and r["hard"]]
        blocks = [ip for ip, r in s.rules.items() if r["kind"] == "block"]
    conn = _conn(s.path)
    try:
        conn.execute("DELETE FROM rules WHERE kind='block'")
        conn.commit()
    finally:
        conn.close()
    for ip in hard_ips:
        s._ipt(ip, False)
    with s.lock:
        for ip in blocks:
            s.rules.pop(ip, None)
    s.ctx.log("已解封全部 IP（%d 个）" % len(blocks), "warn")
    return {"ok": True, "count": len(blocks)}


@router.get("/export.csv", dependencies=[Depends(auth.require_user)])
def export_csv() -> Response:
    s = _need_store()
    conn = _conn(s.path)
    try:
        rows = conn.execute("SELECT * FROM ips ORDER BY last_seen DESC").fetchall()
    finally:
        conn.close()
    with s.lock:
        rules = dict(s.rules)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["IP", "首次访问", "最近访问", "请求数", "最近方法", "最近路径", "最近状态", "规则", "备注"])
    for r in rows:
        rule = rules.get(r["ip"]) or {}
        writer.writerow([
            r["ip"], _fmt(r["first_seen"]), _fmt(r["last_seen"]), r["hits"],
            r["last_method"], r["last_path"], r["last_status"],
            {"block": "封禁", "allow": "白名单"}.get(rule.get("kind"), ""),
            rule.get("note", ""),
        ])
    name = "ip-guard-%s.csv" % time.strftime("%Y%m%d-%H%M")
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="%s"' % name},
    )
