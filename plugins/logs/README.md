# 日志查看（logs）

只允许读取白名单目录下的文件，默认：`/var/log`、`/var/www`、`/etc/nginx`、面板 `data/`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/logs/roots` | 当前白名单 |
| GET | `/api/p/logs/list?path=/var/log` | 目录内文件（按修改时间倒序） |
| GET | `/api/p/logs/tail?path=/var/log/nginx/error.log&lines=200&grep=error` | 尾部内容，可关键字过滤 |
| GET | `/api/p/logs/journal?unit=nginx&lines=200` | systemd 日志 |

要点：

- 只读文件尾部最多 1MB，不会因日志巨大而卡死。
- 想放行别的目录，改 `data/plugins/logs/state.json` 里的 `roots` 数组，重启面板生效。
- 路径会做 `resolve` 后再比对白名单，符号链接跳出白名单也会被拒绝。
