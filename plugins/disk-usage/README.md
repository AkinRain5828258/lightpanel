# 磁盘占用分析（disk-usage）

定位“磁盘被谁吃满了”。所有接口都需要登录面板，路径限制在 `PANEL_FILE_ROOT` 内。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/disk-usage/overview` | 各挂载点容量与使用率（读 `/proc/mounts`） |
| GET | `/api/p/disk-usage/du?path=/var&depth=1&limit=20` | 按目录统计体积，倒序返回 |
| GET | `/api/p/disk-usage/files?path=/var&min_mb=100&limit=20` | 找出超过阈值的大文件 |

示例：

```bash
curl -b 'lp_session=...' 'http://127.0.0.1:8899/api/p/disk-usage/du?path=/var/www&depth=1'
```

`du` 最多跑 120 秒，`find` 同样；超大目录建议先缩小 `path`。
