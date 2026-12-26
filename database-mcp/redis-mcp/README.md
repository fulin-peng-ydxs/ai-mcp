# Redis

[数据源配置](../agent-works/database/datasource.md) · [启动脚本](run.sh) · [命令实现](src/main/java/local/mcp/Redis.java)

`connection` 必填 `host`、`port` 和整数库编号 `database`，按需填写 `username`。无密码时将 `password` 设为空字符串

| 操作 | 行为 |
| --- | --- |
| `health_check` | 选库后执行 `PING` |
| `scan_keys`、`keys` | 用 `pattern` 限定业务前缀，按返回的 `cursor` 翻页，直到游标为 0。`limit` 仅提示每页数量 |
| `get` | 返回类型、值和剩余有效期。列表和有序集合只取前 100 项，哈希和集合读取全部成员 |
| `ttl` | 返回剩余秒数，-1 表示永久有效，-2 表示键不存在 |
| `set`、`del` | 写入或删除单个键，写入时可用 `ttl_seconds` 设置有效期 |

## 命令权限

`policy.commands` 限制 `execute_command`、`set` 和 `del`。其他工具用 [`policy.tools`](../agent-works/database/datasource.md#写入与查询) 控制。未识别为只读的命令按写操作检查。通用命令入口禁止切换数据库、重新认证和执行 `KEYS`
