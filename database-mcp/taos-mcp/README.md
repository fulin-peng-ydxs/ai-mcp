# TDengine

[数据源配置](../agent-works/database/datasource.md) · [启动脚本](run.sh) · [连接与元数据](src/main/java/local/mcp/Taos.java)

`connection` 必填 `host`、`port`、`database` 和 `username`。`port` 使用 REST 服务端口

| 操作 | 行为 |
| --- | --- |
| `health_check` | 比对 `SELECT DATABASE()` 与配置的库名 |
| `list_tables`、`list_stables` | 前者列出普通表和子表，后者列出超级表 |
| `describe_table` | 查看字段和标签（TAG） |
| `query_sql` | 查询时指定时间范围，减少扫描量。返回行数受 `maxQueryRows` 限制 |
| `execute_sql` | 启用写入前核实版本和[操作授权](../agent-works/database/datasource.md#写入与查询)，不能依赖事务回滚 |
