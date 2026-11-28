# 端口占用（ports）

读取 `ss -lntup`，把监听端口、协议、进程名和 pid 列出来。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/p/ports/list` | 全部监听端口 |
| GET | `/api/p/ports/port/8899` | 只看某个端口 |
| POST | `/api/p/ports/kill` | `{"pid":1234,"signal":"TERM","confirm":true}` |

说明：

- `kill` 必须显式传 `confirm=true`，只支持 `TERM / KILL / HUP`。
- 拒绝操作 `pid=1/2`（init 与 kthreadd）。
- 面板以 root 运行时才能看到其他用户的进程名；普通用户只拿到端口。
