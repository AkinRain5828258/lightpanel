# 目录备份（backup）

把站点和配置目录打成 `tar.gz` 放进面板数据目录，按份数自动清理。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/backup/config` | 当前目录与保留份数 |
| POST | `/api/p/backup/config` | `{"dirs":["/var/www","/etc/nginx"],"keep":3}` |
| POST | `/api/p/backup/create` | 立即备份，可临时传 `dirs` |
| GET | `/api/p/backup/list` | 已有备份与总占用 |
| GET | `/api/p/backup/download?name=backup-20261128-120000.tar.gz` | 下载 |
| DELETE | `/api/p/backup/{name}` | 删除某一份 |
| POST | `/api/p/backup/prune` | `{"keep":3}` 只保留最近 N 份 |

要点：

- 备份文件位于 `data/plugins/backup/backups/`，命名固定为 `backup-YYYYmmdd-HHMMSS.tar.gz`。
- 目录必须是绝对路径、存在，且在 `PANEL_FILE_ROOT` 内；拒绝 `/` 之外越级。
- `tar` 超时 600 秒，创建失败会删掉半成品，不会留下坏包。
- 只备份文件，不含 MySQL 数据；需要数据库时用面板「计划任务」跑 `mysqldump` 后再打包。
