# 达梦 DM

[数据源配置](../agent-works/database/datasource.md) · [启动脚本](run.sh) · [驱动与元数据](src/main/java/local/mcp/Dm.java)

`connection` 必填 `host`、`port`、`username`、`schema`、`driver`。驱动版本取自 `~/.m2/repository/com/dm/dm8-jdbc/`，不同版本独立加载。指定版本缺失时先核对项目依赖，不自行替换驱动

| 操作 | 行为 |
| --- | --- |
| `health_check` | 设置目标模式后查询 `DUAL` |
| `list_tables`、`describe_table` | 列出当前模式的表和视图，按表名精确查字段 |
| `query_sql` | 支持 `SELECT`、`WITH`，用 `ROWNUM` 限制返回行数 |
| `execute_sql` | 可逐项授权 `INSERT`、`UPDATE`、`DELETE`、`MERGE` 和结构变更 |

## 写入限制

- `requireWhere` 默认开启，检查 `UPDATE` 和 `DELETE` 的外层 `WHERE`
- 事务性写入超过 `maxAffectedRows` 时回滚，默认上限 1000 行
- `CREATE`、`ALTER`、`DROP`、`TRUNCATE`、`COMMENT` 需[单独授权](../agent-works/database/datasource.md#写入与查询)，不能依赖事务回滚
