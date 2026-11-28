# IP 审计与封禁（ip-guard）

LightPanel 插件：记录访问面板的每一个 IP、时间、请求路径、状态码与 UA，并支持白名单、手动封禁、自动封禁和可选的 iptables 硬拦截。

管理页面：`http://<面板地址>/api/p/ip-guard/ui`（也可以直接访问 `/api/p/ip-guard`，会跳转过去）。
面板侧栏「插件」下面会自动列出**所有已安装插件**的入口，点一下就在当前标签直接进入该插件的界面：本插件进自己的 `/ui` 页面；面板自带的备份 / 磁盘 / 探活 / 日志 / Nginx / 端口插件进 `/static/plugin-ui.html?id=<id>` 里的对应操作页。插件卡片上也有「打开插件页」。

## 它记录什么

- 每个请求的 IP、时间、方法、路径、状态码、UA；
- 按 IP 汇总：首次访问、最近访问、请求次数、最近请求；
- 默认忽略 `/static/`、`/favicon.ico` 的噪声（可在设置里打开）；
- 明细最多保留 12000 行，并按「保留天数」（默认 30 天）清理。

采集方式：插件在面板启动时把已有的 ASGI 中间件栈包一层（LightPanel 的插件框架没有中间件注册入口，只能在启动钩子里挂载）。`健康检查` 里的 `middleware` 字段为 `true` 表示采集正常。

## 它怎么管控

两级，互不冲突：

1. **应用层拦截（默认，立即生效）**：命中封禁的 IP 拿到的所有请求都会在面板入口处直接返回 403，不再进入面板的任何路由，也不消耗登录/接口逻辑。解封立即恢复，不需要重启。
2. **iptables 硬拦截（可选）**：封禁时勾选「同时写入 iptables」，会额外在 `INPUT` 链插入一条只针对本面板端口的 `DROP` 规则。该 IP 连 TCP 握手都完成不了。规则随封禁到期自动删除。

白名单优先级最高：白名单 IP 永远不会被手动/自动/防火墙规则挡住（加入白名单时会顺手删掉它的 iptables 规则）。

## 自动封禁

默认开启：同一 IP 在 60 秒内请求超过 150 次 → 自动封禁 15 分钟（仅应用层），并在插件日志里留痕。阈值、窗口、时长都能在页面上改，或选「仅记录不自动封」把自动封禁关掉。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/ip-guard/ui` | 管理页面 |
| GET | `/api/p/ip-guard/stats` | 总览（IP 数、请求数、24h 请求、当前封禁、当前 IP） |
| GET | `/api/p/ip-guard/ips?q=&only=&limit=` | IP 列表（`only=blocked/allowed` 过滤） |
| GET | `/api/p/ip-guard/events?ip=&limit=` | 请求明细 |
| GET | `/api/p/ip-guard/rules` | 封禁/白名单规则 |
| POST | `/api/p/ip-guard/block` | `{"ip":"1.2.3.4","minutes":60,"note":"","hard":false,"confirm_self":false}` |
| POST | `/api/p/ip-guard/unblock` | `{"ip":"1.2.3.4"}` |
| POST | `/api/p/ip-guard/allow` / `unallow` | 白名单增删 |
| POST | `/api/p/ip-guard/settings` | 修改设置 |
| POST | `/api/p/ip-guard/clear` | `{"confirm":true}` 清空访问记录（规则保留） |
| POST | `/api/p/ip-guard/unblock-all` | 解封全部 |
| GET | `/api/p/ip-guard/export.csv` | 导出访问汇总（带 BOM，Excel 直接开） |

写操作需要带请求头 `X-Requested-With: LightPanel`（面板的跨站防护），页面里已经处理。所有接口都需要面板登录态。

## 安装

1. 面板 → 插件 → 安装插件，上传 `ip-guard-1.0.0.zip`；
2. 提示「需要重启」→ 点重启，或 `systemctl restart lightpanel`；
3. 打开 `/api/p/ip-guard/ui`。

插件数据在 `data/plugins/ip-guard/`：`ip_guard.db`（SQLite，WAL）、`plugin.log`、`state.json`（设置）、`unblock-all.sh`。

## 安全提醒

- **不要随手封自己**：封禁请求如果来自你自己的 IP，接口会拒绝；页面会要求额外勾选「我知道会把我锁在面板外面」。真的封了，管理页面会立刻 403。
- **被硬拦截锁在面板外怎么救**：SSH/VNC 登录服务器，执行
  ```bash
  sudo bash /opt/lightpanel/data/plugins/ip-guard/unblock-all.sh
  ```
  该脚本由插件生成，只删除「面板端口 + DROP」的规则，不动别的防火墙配置；也可以 `bash unblock-all.sh 8899` 指定端口。
- 硬拦截依赖 `iptables`；系统没有 iptables（只有 nft 且无兼容层）时会退化为只做应用层拦截，并写插件日志。
- 自动封禁不会封 `127.0.0.1`；回环地址也不能手动封。
- 插件只对「直连面板端口」的 IP 生效。若面板前面挂了 nginx/反代，请确认面板启动参数带 `--proxy-headers` 且反代传了 `X-Forwarded-For`，否则所有请求看起来都来自反代 IP。

## 卸载

面板 → 插件 → 卸载。数据目录会保留；要一并清理：
```bash
rm -rf /opt/lightpanel/data/plugins/ip-guard
```
卸载前建议先 `unblock-all`，避免残留 iptables 规则（重启面板也不会自动清掉内核规则，脚本仍可用）。
