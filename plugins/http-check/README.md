# 站点探活（http-check）

添加 URL 后随时检测：状态码是否符合预期、耗时、HTTPS 证书剩余天数，并保留最近 15 次记录。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/http-check/list` | 目标列表 + 最近一次结果 |
| POST | `/api/p/http-check/add` | `{"name":"主站","url":"https://example.com","expect":200}` |
| DELETE | `/api/p/http-check/{id}` | 删除目标 |
| POST | `/api/p/http-check/check` | 立即检测全部，可传 `{"ids":["ab12"]}` |
| GET | `/api/p/http-check/history/{id}` | 最近 15 次历史 |

要点：

- 最多 50 个目标，并发 5 路，单次超时 10 秒。
- `expect` 默认 200；301/302 会被 urllib 自动跟随，最终状态码参与比较。
- HTTPS 目标会额外解析证书 `notAfter`，剩余天数 ≤30 时健康检查会提示。
- 想做定时检测，配合面板「计划任务」：`*/5 * * * * curl -s -X POST -H 'X-Requested-With: LightPanel' -b ...`。
