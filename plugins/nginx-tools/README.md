# Nginx 助手（nginx-tools）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/nginx-tools/status` | 版本、是否 active、`nginx -t` 结果 |
| GET | `/api/p/nginx-tools/sites` | 站点清单（server_name / listen / root / ssl） |
| POST | `/api/p/nginx-tools/test` | 只做配置检查 |
| POST | `/api/p/nginx-tools/reload` | 先 `-t` 再 reload；检查失败不重载 |
| GET | `/api/p/nginx-tools/certs` | 证书剩余天数 |

要点：

- 站点清单来自 `nginx -T` 的完整输出，按 `# configuration file` 分节，再做大括号配对取 `server {}`。
- `reload` 走 `systemctl reload nginx`，无 systemd 时退化为 `nginx -s reload`。
- 证书默认扫 `/etc/letsencrypt/live/*/cert.pem`；想加别的路径，写 `data/plugins/nginx-tools/state.json` 的 `extra_certs`。
- 依赖系统里的 `openssl` 命令解析证书到期时间。
