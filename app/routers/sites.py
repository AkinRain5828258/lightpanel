"""网站管理：生成 Nginx 站点配置、测试并平滑重载。"""
import os
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, config, db, shell

router = APIRouter(prefix="/api/sites", tags=["sites"], dependencies=[Depends(auth.require_user)])

DOMAIN_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9.\-]{0,251}[a-zA-Z0-9])?$")
CONF_DIRS = ["/www/server/panel/vhost/nginx", "/etc/nginx/conf.d", "/usr/local/nginx/conf/conf.d"]
_CONF_CACHE: dict[str, str | None] = {}


def nginx_bin() -> str | None:
    return shell.which("nginx") or ("/usr/sbin/nginx" if os.path.exists("/usr/sbin/nginx") else None)


def nginx_included_dirs() -> set[str]:
    """解析 nginx -T，返回真正被 include 的配置目录。"""
    binary = nginx_bin()
    if not binary:
        return set()
    _code, out, err = shell.run([binary, "-T"], timeout=30)
    dirs: set[str] = set()
    for line in ((out or "") + "\n" + (err or "")).splitlines():
        text = line.strip()
        if text.startswith("include ") and text.endswith(";"):
            pattern = text[len("include "):-1].strip()
            directory = os.path.dirname(pattern)
            if directory:
                dirs.add(directory)
    return dirs


def conf_dir() -> str | None:
    """优先选 nginx 实际加载的目录，避免写到宝塔残留的 vhost 目录导致配置不生效。"""
    if "dir" in _CONF_CACHE:
        return _CONF_CACHE["dir"]
    included = nginx_included_dirs()
    result: str | None = None
    for candidate in CONF_DIRS:
        if candidate in included and os.path.isdir(candidate):
            result = candidate
            break
    if result is None:
        for candidate in CONF_DIRS:
            if os.path.isdir(candidate):
                result = candidate
                break
    _CONF_CACHE["dir"] = result
    return result


def require_nginx() -> tuple[str, str]:
    binary = nginx_bin()
    directory = conf_dir()
    if not binary:
        raise HTTPException(status_code=400, detail="未检测到 Nginx，请先安装：apt install nginx 或 yum install nginx")
    if not directory:
        raise HTTPException(status_code=400, detail="未找到 Nginx 站点配置目录（conf.d）")
    return binary, directory


def conf_path(domain: str) -> str:
    directory = conf_dir() or "/etc/nginx/conf.d"
    return os.path.join(directory, f"lpanel_{domain}.conf")


def nginx_test() -> tuple[int, str]:
    binary = nginx_bin()
    if not binary:
        return 127, "未安装 Nginx"
    code, out, err = shell.run([binary, "-t"], timeout=20)
    return code, (err or out)


def nginx_reload() -> tuple[int, str]:
    binary = nginx_bin()
    if not binary:
        return 127, "未安装 Nginx"
    code, _out, err = shell.run([binary, "-s", "reload"], timeout=30)
    if code != 0:
        code2, _o2, e2 = shell.run(["systemctl", "reload", "nginx"], timeout=30)
        if code2 == 0:
            return 0, ""
        return code, err or e2
    return 0, ""


def render(site: dict) -> str:
    domain = site["domain"]
    root = site["root"]
    index_file = site["index_file"] or "index.html index.htm"
    extra = (site.get("extra") or "").strip()
    kind = site["kind"]
    head = f"""server {{
    listen 80;
    listen [::]:80;
    server_name {domain};

    root {root};
    index {index_file};

    access_log /var/log/nginx/{domain}.access.log;
    error_log /var/log/nginx/{domain}.error.log warn;
"""
    if kind == "php":
        sock = site.get("php_sock") or "unix:/run/php/php-fpm.sock"
        body = f"""
    location / {{
        try_files $uri $uri/ /index.php?$query_string;
    }}

    location ~ \\.php$ {{
        include fastcgi_params;
        fastcgi_pass {sock};
        fastcgi_index index.php;
        fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;
        fastcgi_read_timeout 300;
    }}

    location ~ /\\.(?!well-known).* {{
        deny all;
    }}
"""
    elif kind == "proxy":
        upstream = site.get("proxy_pass") or "http://127.0.0.1:8080"
        body = f"""
    location / {{
        proxy_pass {upstream};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 300s;
    }}
"""
    else:
        body = """
    location / {
        try_files $uri $uri/ =404;
    }
"""
    tail = ""
    if extra:
        tail = "\n    # 自定义规则\n" + "\n".join("    " + line for line in extra.splitlines()) + "\n"
    return head + body + tail + "}\n"


class SiteIn(BaseModel):
    domain: str
    root: str
    kind: str = "static"
    php_sock: str = ""
    proxy_pass: str = ""
    index_file: str = "index.html index.htm"
    extra: str = ""


def validate(payload: SiteIn) -> None:
    if not DOMAIN_RE.match(payload.domain):
        raise HTTPException(status_code=400, detail="域名格式不正确，例如 example.com")
    if not os.path.isabs(payload.root) or ".." in payload.root:
        raise HTTPException(status_code=400, detail="站点目录必须是绝对路径，且不能包含 ..")
    if payload.kind not in ("static", "php", "proxy"):
        raise HTTPException(status_code=400, detail="站点类型只能是 static / php / proxy")
    if payload.kind == "proxy" and not re.match(r"^http(s)?://[^\s]+$", payload.proxy_pass):
        raise HTTPException(status_code=400, detail="反向代理地址需以 http:// 或 https:// 开头")


def php_versions() -> list[dict]:
    """探测本机 php-fpm 套接字与 9000 端口。"""
    versions = []
    for directory in ("/run/php", "/var/run/php"):
        if not os.path.isdir(directory):
            continue
        for name in os.listdir(directory):
            if name.endswith(".sock"):
                path = os.path.join(directory, name)
                match = re.search(r"php([0-9.]+)", name)
                label = f"PHP {match.group(1)}" if match else name
                versions.append({"label": label, "value": f"unix:{path}"})
    code, out, _ = shell.run(["systemctl", "list-units", "--type=service", "--no-legend", "--no-pager"], timeout=15)
    if code == 0 and "php" in out:
        for line in out.splitlines():
            unit = line.split()[0] if line.split() else ""
            if unit.startswith("php") and unit.endswith(".service"):
                versions.append({"label": f"{unit}（TCP 9000）", "value": "127.0.0.1:9000"})
    if not versions:
        versions.append({"label": "PHP-FPM（默认套接字）", "value": "unix:/run/php/php-fpm.sock"})
    # 去重
    seen = set()
    unique = []
    for item in versions:
        if item["value"] not in seen:
            seen.add(item["value"])
            unique.append(item)
    return unique


@router.get("")
def list_sites() -> dict:
    rows = db.query("SELECT * FROM sites ORDER BY id DESC")
    for row in rows:
        path = conf_path(row["domain"])
        row["conf_exists"] = os.path.exists(path)
        row["ssl"] = False
        if row["conf_exists"]:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                row["ssl"] = "listen 443" in text or "ssl_certificate" in text
            except OSError:
                pass
    return {
        "sites": rows,
        "nginx": {"available": nginx_bin() is not None, "conf_dir": conf_dir()},
        "php": php_versions(),
    }


@router.post("")
def create_site(payload: SiteIn) -> dict:
    validate(payload)
    require_nginx()
    if db.query_one("SELECT id FROM sites WHERE domain=?", (payload.domain,)):
        raise HTTPException(status_code=400, detail="该域名已存在")
    if not os.path.isdir(payload.root):
        try:
            os.makedirs(payload.root, exist_ok=True)
            os.chmod(payload.root, 0o755)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"创建站点目录失败：{exc}")
    site = payload.model_dump()
    site_id = db.execute(
        "INSERT INTO sites(domain, root, kind, php_sock, proxy_pass, index_file, extra, enabled, created_at) "
        "VALUES(?,?,?,?,?,?,?,1,?)",
        (
            site["domain"],
            site["root"],
            site["kind"],
            site["php_sock"],
            site["proxy_pass"],
            site["index_file"],
            site["extra"],
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    path = conf_path(site["domain"])
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(render(dict(site, enabled=1)))
    except OSError as exc:
        db.execute("DELETE FROM sites WHERE id=?", (site_id,))
        raise HTTPException(status_code=400, detail=f"写入配置失败：{exc}")
    code, message = nginx_test()
    if code != 0:
        os.unlink(path)
        db.execute("DELETE FROM sites WHERE id=?", (site_id,))
        raise HTTPException(status_code=400, detail=f"Nginx 配置校验失败，已回滚：\n{message}")
    reload_code, reload_msg = nginx_reload()
    if reload_code != 0:
        raise HTTPException(status_code=400, detail=f"配置已写入但重载失败：{reload_msg}")
    # 放一个占位首页，避免首次访问 403/404
    index_file = os.path.join(site["root"], "index.html")
    if site["kind"] != "php" and not os.path.exists(index_file):
        try:
            with open(index_file, "w", encoding="utf-8") as fh:
                fh.write(f"<!doctype html><meta charset=\"utf-8\"><title>{site['domain']}</title>"
                         f"<body style=\"font-family:system-ui;padding:48px\"><h1>{site['domain']}</h1>"
                         f"<p>站点已创建，请上传内容替换此页面。</p>")
        except OSError:
            pass
    return {"ok": True, "id": site_id, "conf": path}


@router.put("/{site_id}")
def update_site(site_id: int, payload: SiteIn) -> dict:
    validate(payload)
    require_nginx()
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    old_domain = row["domain"]
    db.execute(
        "UPDATE sites SET domain=?, root=?, kind=?, php_sock=?, proxy_pass=?, index_file=?, extra=? WHERE id=?",
        (
            payload.domain,
            payload.root,
            payload.kind,
            payload.php_sock,
            payload.proxy_pass,
            payload.index_file,
            payload.extra,
            site_id,
        ),
    )
    path = conf_path(payload.domain)
    backup = None
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            backup = fh.read()
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(render(dict(payload.model_dump(), enabled=1)))
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"写入配置失败：{exc}")
    code, message = nginx_test()
    if code != 0:
        if backup is not None:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(backup)
        db.execute(
            "UPDATE sites SET domain=?, root=?, kind=?, php_sock=?, proxy_pass=?, index_file=?, extra=? WHERE id=?",
            (old_domain, row["root"], row["kind"], row["php_sock"], row["proxy_pass"], row["index_file"], row["extra"], site_id),
        )
        raise HTTPException(status_code=400, detail=f"Nginx 校验失败，已回滚：\n{message}")
    if payload.domain != old_domain:
        old_conf = conf_path(old_domain)
        if os.path.exists(old_conf) and old_conf != path:
            os.unlink(old_conf)
    reload_code, reload_msg = nginx_reload()
    if reload_code != 0:
        raise HTTPException(status_code=400, detail=f"重载失败：{reload_msg}")
    return {"ok": True}


@router.post("/{site_id}/toggle")
def toggle_site(site_id: int) -> dict:
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    path = conf_path(row["domain"])
    enabled = bool(row["enabled"])
    if enabled:
        if os.path.exists(path):
            os.rename(path, path + ".disabled")
    else:
        if os.path.exists(path + ".disabled"):
            os.rename(path + ".disabled", path)
    if enabled and not os.path.exists(path) and not os.path.exists(path + ".disabled"):
        raise HTTPException(status_code=400, detail="配置文件不存在，请先编辑并保存以重新生成")
    db.execute("UPDATE sites SET enabled=? WHERE id=?", (0 if enabled else 1, site_id))
    code, message = nginx_test()
    if code != 0:
        # 回滚
        if enabled and os.path.exists(path + ".disabled"):
            os.rename(path + ".disabled", path)
        db.execute("UPDATE sites SET enabled=? WHERE id=?", (1 if enabled else 0, site_id))
        raise HTTPException(status_code=400, detail=f"配置校验失败，已回滚：\n{message}")
    reload_code, reload_msg = nginx_reload()
    if reload_code != 0:
        raise HTTPException(status_code=400, detail=f"重载失败：{reload_msg}")
    return {"ok": True, "enabled": not enabled}


@router.delete("/{site_id}")
def delete_site(site_id: int, remove_files: bool = False) -> dict:
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    for path in (conf_path(row["domain"]), conf_path(row["domain"]) + ".disabled"):
        if os.path.exists(path):
            os.unlink(path)
    db.execute("DELETE FROM sites WHERE id=?", (site_id,))
    if remove_files:
        import shutil

        root = row["root"]
        if root and root not in ("/", "/root", "/etc", "/usr", "/var") and os.path.isdir(root):
            shutil.rmtree(root, ignore_errors=True)
    nginx_test()
    nginx_reload()
    return {"ok": True}


@router.get("/{site_id}/config")
def get_config(site_id: int) -> dict:
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    path = conf_path(row["domain"])
    if not os.path.exists(path):
        path = path + ".disabled"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="配置文件不存在，请先保存一次站点信息以生成配置")
    with open(path, encoding="utf-8", errors="replace") as fh:
        return {"path": path, "content": fh.read()}


class ConfigIn(BaseModel):
    content: str


@router.post("/{site_id}/config")
def save_config(site_id: int, payload: ConfigIn) -> dict:
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    path = conf_path(row["domain"])
    if not os.path.exists(path):
        path = path + ".disabled"
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="配置文件不存在")
    with open(path, encoding="utf-8", errors="replace") as fh:
        backup = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(payload.content)
    code, message = nginx_test()
    if code != 0:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(backup)
        raise HTTPException(status_code=400, detail=f"配置有误，已回滚：\n{message}")
    reload_code, reload_msg = nginx_reload()
    if reload_code != 0:
        raise HTTPException(status_code=400, detail=f"重载失败：{reload_msg}")
    return {"ok": True}


class SslIn(BaseModel):
    email: str

@router.post("/{site_id}/ssl")
def issue_ssl(site_id: int, payload: SslIn) -> dict:
    if not shell.which("certbot"):
        raise HTTPException(
            status_code=400,
            detail="未安装 certbot，请先执行：apt install certbot python3-certbot-nginx 或 yum install certbot python3-certbot-nginx",
        )
    row = db.query_one("SELECT * FROM sites WHERE id=?", (site_id,))
    if not row:
        raise HTTPException(status_code=404, detail="站点不存在")
    code, out, err = shell.run(
        [
            "certbot",
            "--nginx",
            "-d",
            row["domain"],
            "--non-interactive",
            "--agree-tos",
            "-m",
            payload.email,
            "--redirect",
        ],
        timeout=180,
    )
    output = (out + "\n" + err).strip()
    if code != 0:
        raise HTTPException(status_code=400, detail=f"证书签发失败：\n{output[-3000:]}")
    nginx_reload()
    return {"ok": True, "output": output[-2000:]}


@router.post("/nginx/test")
def test_nginx() -> dict:
    code, message = nginx_test()
    return {"ok": code == 0, "message": message}


@router.post("/nginx/reload")
def reload_nginx() -> dict:
    code, message = nginx_reload()
    if code != 0:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True}


@router.get("/nginx/status")
def nginx_status() -> dict:
    code, out, err = shell.run(["systemctl", "is-active", "nginx"], timeout=10)
    version = ""
    binary = nginx_bin()
    if binary:
        _c, v, e = shell.run([binary, "-v"], timeout=10)
        version = (e or v).splitlines()[0] if (e or v) else ""
    return {
        "installed": binary is not None,
        "active": out.strip() == "active",
        "state": out.strip() or "unknown",
        "version": version,
        "conf_dir": conf_dir(),
        "binary": binary or "",
    }


@router.get("/php-versions")
def get_php_versions() -> list[dict]:
    return php_versions()
