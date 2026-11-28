# LightPanel · 轻量 Linux 服务器运维面板

一个用 **FastAPI + 原生前端** 实现的轻量化服务器面板，参考宝塔面板的操作习惯，但只保留真正高频的功能：监控、文件、网站、服务、进程、计划任务、防火墙、终端、插件。

- 单进程运行，内存占用约 60–120 MB（远低于宝塔）
- 零前端构建步骤：HTML + CSS + 原生 JS，xterm.js 已本地化，不依赖外网 CDN
- 全部操作走 API，前端是薄壳，便于二次开发和接入自动化
- 所有危险操作（改 Nginx 配置、删文件）都有 `nginx -t` 校验与自动回滚

---

## 功能一览

| 模块 | 能力 |
| --- | --- |
| 仪表盘 | CPU / 内存 / 磁盘 / 负载 / 网络 / 磁盘 IO 实时曲线（后台每秒采样），分区占用，运行环境探测 |
| 文件管理 | 目录浏览、面包屑跳转、新建、重命名、权限(755)、在线编辑文本、上传/下载、批量删除、tar.gz/zip 压缩、解压 |
| 网站管理 | 建站（静态 / PHP / 反向代理）、生成 vhost、启停、在线编辑配置、`nginx -t` 校验、平滑重载、certbot 一键申请 SSL；vhost 目录由 `nginx -T` 实际 include 结果自动判定（宝塔/军哥等第三方环境也不会写错位置） |
| 系统服务 | systemd 服务列表、启动/停止/重启/重载、开机自启、journalctl 日志查看 |
| 进程管理 | 按 CPU/内存排序、命令行查看、结束进程 |
| 计划任务 | crontab 表达式/预设、立即执行、写入 `/etc/cron.d`（面板挂了任务照跑） |
| 防火墙 | 自动识别 ufw / firewalld，启停、放行/拒绝端口、来源限制、规则删除 |
| 终端 | 基于 PTY 的真交互终端（xterm.js + WebSocket），支持 vim/top |
| 插件 | 上传 zip 安装、启用/禁用、卸载、日志查看、健康检查、一键重启面板、下载示例插件；插件接口挂在 `/api/p/<id>`，单个插件崩溃不影响面板 |
| 设置 | 修改密码、会话失效、面板参数与环境探测 |

---

## 系统要求

- Linux（Debian 10+ / Ubuntu 18.04+ / CentOS 7+ / Alma / Rocky / openEuler 均可）
- Python **3.9+**（推荐 3.11）
- systemd
- 可选但强烈建议：`nginx`、`ufw`、`certbot`（用到对应功能时再装）

---

## 一键安装

```bash
# 1. 上传并解压
tar -xzf lightpanel.zip && cd lightpanel

# 2. 执行安装（需要 root）
sudo bash install.sh
```

安装脚本会完成：依赖安装 → 创建虚拟环境 → 生成 `.env`（含随机密钥）→ 自动放行防火墙端口（识别 firewalld / ufw / iptables）→ 注册 systemd 服务 → 启动、健康检查与端口自检，最后打印访问地址、防火墙状态和排查命令。

自定义端口/目录，或跳过防火墙改动：

```bash
PANEL_PORT=8898 INSTALL_DIR=/opt/lightpanel sudo -E bash install.sh
PANEL_OPEN_FIREWALL=0 sudo -E bash install.sh   # 不自动改防火墙，自行管理
```

### 首次使用

1. 浏览器打开 `http://服务器IP:8899`
2. 首次访问是初始化页，设置管理员账号（密码至少 8 位）
3. 登录后进入仪表盘

> 面板端口默认 **8899**，安装脚本会自动放行（检测到已启用的 firewalld / ufw，或退化到 iptables 并尽量持久化）。放行结果写入 `<安装目录>/.firewall_rule`，`uninstall.sh` 会据此精确回滚。
> 若自检失败，脚本会直接打印当前防火墙状态和应当执行的手动命令；云服务器还需要在云厂商安全组放行入方向 TCP 8899（阿里云控制台 → 安全组 → 入方向）。

---

## 手动安装（不用脚本）

```bash
sudo mkdir -p /opt/lightpanel && sudo cp -a app web requirements.txt /opt/lightpanel/
cd /opt/lightpanel
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # 修改 PANEL_SECRET 与端口
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8899
```

开机自启参照 `lightpanel.service` 模板放到 `/etc/systemd/system/`，`systemctl daemon-reload && systemctl enable --now lightpanel`。

---

## 目录结构

```
lightpanel/
├── app/
│   ├── main.py           # FastAPI 入口、CSRF/安全头中间件
│   ├── config.py         # 环境变量与路径
│   ├── db.py             # SQLite（用户、站点、设置）
│   ├── auth.py           # PBKDF2 密码、HMAC 会话、登录限速
│   ├── monitor.py        # 每秒采样的系统指标线程
│   ├── shell.py          # 命令执行（不经 shell，天然防注入）
│   ├── plugins.py        # 插件框架：扫描、加载、安装/卸载、钩子、重启
│   └── routers/          # auth / system / files / sites / services / cron / firewall / terminal / plugins
│── plugins/              # 插件目录（每个插件一个子目录）
├── web/
│   ├── index.html        # 主界面
│   ├── login.html        # 登录与初始化
│   └── static/
│       ├── css/app.css
│       ├── js/app.js     # 全部前端逻辑（无框架）
│       └── vendor/       # xterm.js + fit addon（MIT，本地化）
├── install.sh / uninstall.sh
├── lightpanel.service
├── requirements.txt
└── .env.example
```

---

## 配置项（`/opt/lightpanel/.env`）

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `PANEL_SECRET` | 会话签名密钥，泄露等于可伪造登录 | 安装时随机生成 |
| `PANEL_HOST` | 监听地址 | `0.0.0.0` |
| `PANEL_PORT` | 端口 | `8899` |
| `PANEL_FILE_ROOT` | 文件管理器根目录，可限制为 `/www` 等 | `/` |
| `PANEL_SESSION_TTL` | 会话有效期（秒） | `604800` |
| `PANEL_DATA_DIR` | SQLite 与数据目录 | `<安装目录>/data` |

修改后：`systemctl restart lightpanel`。

---

## 安全设计

1. **密码**：PBKDF2-HMAC-SHA256，26 万次迭代 + 随机盐，不存明文。
2. **会话**：HMAC-SHA256 签名的 Cookie（HttpOnly / SameSite=Lax），签名内绑定密码哈希 → **改密码即让其他设备会话全部失效**。
3. **CSRF**：所有写操作必须带 `X-Requested-With: LightPanel` 自定义头，浏览器跨站无法伪造；并配合 SameSite。
4. **登录限速**：同 IP 5 分钟内失败 6 次即锁定。
5. **命令注入**：后端从不拼 shell 字符串，统一 `subprocess.run(list)`；cron 命令是唯一需要 shell 语义的地方，且只允许 root 维护的 `/etc/cron.d`。
6. **路径穿越**：所有文件路径做 `abspath + normpath` 后校验是否在 `PANEL_FILE_ROOT` 内；解压时逐个成员校验，防止 zip-slip。
7. **配置安全**：Nginx 写入前 `nginx -t`，失败自动回滚并恢复旧配置；站点停用只是把配置改名 `.disabled`，随时可恢复。
8. **响应头**：`X-Frame-Options: DENY`、CSP、`nosniff`、`Referrer-Policy`。
9. **插件隔离**：单个插件加载失败只记录错误，不影响面板与其他插件；安装包逐个成员校验绝对路径、越级路径、软链接，限制 20MB 包体与 50MB 解压体积；插件接口统一挂 `/api/p/<id>` 前缀并强制登录态。

> **重要**：面板以 root 运行（管理服务、防火墙、Nginx 都需要）。请务必不要直接暴露到公网，推荐以下任一方式：
> - 只监听内网：`PANEL_HOST=127.0.0.1` + SSH 隧道 `ssh -L 8899:127.0.0.1:8899 user@server`
> - Nginx 反代 + HTTPS + IP 白名单 / Basic Auth
> - 云安全组限制来源 IP

---

## 内置插件

仓库自带 6 个开箱即用的插件，`install.sh` 会自动装进 `/opt/lightpanel/plugins/`，重启面板后出现在「插件」页。全部接口都需要登录面板（`lp_session` Cookie），并且都限制在 `PANEL_FILE_ROOT` 之内。

| 插件 | 作用 | 主要接口 |
| --- | --- | --- |
| `disk-usage` | 挂载点占用、目录体积排行、大文件定位 | `/api/p/disk-usage/overview`、`/du?path=`、`/files?path=&min_mb=` |
| `ports` | 监听端口与进程归属，可结束进程（需 `confirm`） | `/api/p/ports/list`、`/port/{port}`、`POST /kill` |
| `logs` | 白名单目录日志浏览、尾部 grep、systemd 日志 | `/api/p/logs/list`、`/tail?path=&grep=`、`/journal?unit=` |
| `http-check` | URL 探活：状态码/耗时/证书剩余天数 + 历史 | `/api/p/http-check/list`、`POST /add`、`POST /check` |
| `backup` | 目录打包 tar.gz、下载、删除、按份数清理 | `POST /api/p/backup/create`、`/list`、`/download` |
| `nginx-tools` | 版本与状态、站点清单、`nginx -t`、安全 reload、证书天数 | `/api/p/nginx-tools/status`、`/sites`、`POST /reload`、`/certs` |

每个插件目录里都有 `README.md`，写了参数、返回结构和注意点。想单独安装某个插件，把它的目录打成 zip（根目录放 `plugin.json`）在「插件」页上传即可。

---

## 插件开发

插件放在 `/opt/lightpanel/plugins/<id>/`，目录名必须与 `plugin.json` 的 `id` 一致（小写字母、数字、`_`、`-`，2-32 位）。

```
plugins/sample/
├── plugin.json   # 清单：id / name / version 必填，author / description / entry 可选
└── plugin.py     # 入口，可导出 router / register / on_startup / on_shutdown / health
```

```python
from fastapi import APIRouter, Depends
from app import auth

router = APIRouter(tags=["sample"])
ctx = None

def register(_ctx):
    global ctx
    ctx = _ctx
    ctx.log("插件已加载")

@router.get("/hello", dependencies=[Depends(auth.require_user)])   # 挂在 /api/p/sample/hello
def hello():
    return {"ok": True}

def health(_ctx):
    return {"status": "ok"}
```

`ctx` 提供 `id`、`meta`、`base_dir`、`data_dir`（`data/plugins/<id>/`）、`log(msg)`（写 `data/plugins/<id>/plugin.log`）、`get_state` / `set_state`（JSON 持久化）、`run(cmd)`。

装完 / 启用 / 禁用 / 卸载后，在「插件」页做任一操作都会提示重启——FastAPI 路由无法热插拔，所以面板会自动重启并刷新页面。界面里也提供「下载示例插件」，装一遍就能看到完整效果。

> 插件代码以面板进程身份运行（systemd 安装时是 root），只安装自己写或可信来源的插件。

---

## 常见问题

**Q：网站模块提示「未检测到 Nginx」？**
A：`apt install nginx` 或 `yum install nginx`，并确认存在 `/etc/nginx/conf.d` 目录。面板生成的配置为 `/etc/nginx/conf.d/lpanel_<域名>.conf`，可自行检查。

**Q：申请 SSL 失败？**
A：需要 `certbot` 与 nginx 插件（`apt install certbot python3-certbot-nginx`），域名已解析到本机，且 80 端口可从公网访问。

**Q：防火墙改了之后 SSH 连不上？**
A：说明 22 端口没放行。面板本身不修改 SSH 配置，若已锁死可用云厂商 VNC 控制台登录后 `ufw allow 22/tcp`。

**Q：文件管理器能不能只看某个目录？**
A：`.env` 里设置 `PANEL_FILE_ROOT=/www`，重启后面板只能访问该目录及其子目录。

**Q：如何升级？**
A：用新版本覆盖 `app/` 与 `web/` 目录（不要覆盖 `data/` 和 `.env`），再 `systemctl restart lightpanel`。

**Q：日志在哪？**
A：`journalctl -u lightpanel -f`；面板自身不额外写日志文件，插件日志在 `data/plugins/<id>/plugin.log`（也可在「插件」页点「日志」直接看）。

**Q：插件装了/改了没生效？**
A：插件在面板启动时加载，装完请点「重启面板」或 `systemctl restart lightpanel`；「插件」页的「待重启生效」标签就是这个意思。

---

## 卸载

```bash
sudo bash uninstall.sh          # 停止并移除服务，保留安装目录
sudo bash uninstall.sh --purge  # 连同数据一并删除
```

> 已创建的 Nginx 站点配置（`/etc/nginx/conf.d/lpanel_*.conf`）和 `/etc/cron.d/lpanel-*` 不会自动删除，需要时手动清理。

---

## 第三方组件

- [xterm.js](https://xtermjs.org/)（MIT License）：`web/static/vendor/`，许可证见 `xterm.LICENSE`。
