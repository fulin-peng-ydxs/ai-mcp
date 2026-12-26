# 数据源与权限

[数据库入口](../../README.md) · [达梦](../../dm-mcp/README.md) · [Redis](../../redis-mcp/README.md) · [TDengine](../../taos-mcp/README.md) · [注册与验证](registration.md)

以下命令在 `~/ai-mcp/database-mcp` 执行

## 选择数据源

执行 `python3 scripts/datasources.py list`，按项目根目录、绑定关系和启用状态筛选候选。对照[本机配置](#本机配置)与项目生效配置，核对环境、地址、端口、库或模式、账号及权限，再确认[宿主可见范围](registration.md)

## 新增或复用连接

目标、账号及权限都匹配时复用已有数据源，跳过 `add`。绑定前核实项目将获得的访问范围

[管理脚本](../../scripts/datasources.py) 用 `add` 创建只读数据源，用 `bind` 关联项目。下例使用达梦，请替换示例 ID 和路径

```sh
python3 scripts/datasources.py add dm dev-a < "$HOME/private/connection.json"
python3 scripts/datasources.py bind dm dev-a my-app "$HOME/projects/my-app"
python3 scripts/datasources.py check
```

- 输入文件仅含 `connection` 和 `password`。连接字段见对应数据库说明。通过受保护的标准输入传递凭据，避免写进命令行或仓库
- `bind` 可重复执行。项目可关联多个库。`check` 校验本地配置和引用，不连接数据库

## 本机配置

| 相对路径 | 内容 |
| --- | --- |
| `config/<类型>/<ID>.json` | 连接参数、`enabled` 和 `policy`。设置 `enabled=false` 停用，保留项目绑定 |
| `secrets/<类型>/<ID>.json` | 明文 `password` |
| `config/projects/<项目ID>.json` | 项目根目录 `root` 和按类型分组的 `sources` |

类型为 `dm`、`redis` 或 `taos`。数据源和项目 ID 长度为 1 至 80 个字符，限小写字母、数字、短横线和下划线，以字母或数字开头

目录权限设为 `0700`，文件设为 `0600`。修改时在同一目录原子替换，重新执行 `check`，确认私有文件符合 [Git 忽略规则](../../../.gitignore)且未被追踪。新请求读取最新配置

## 写入与查询

每个数据源独立配置 `policy`。用独立的最小权限账号隔离环境，项目映射和语句过滤不能代替数据库授权

| 字段 | 作用 |
| --- | --- |
| `tools` | 限制可调用的业务工具 |
| `writable`、`writes` | 写入总开关默认关闭。开启后仍须逐项允许 SQL 操作或 Redis 命令 |
| `queries`、`forbidden` | 允许的 SQL 查询类型与禁止关键字，使用大写 |
| `maxQueryRows` | 查询返回行数上限，默认 1000 |

写操作默认 `dry_run=true`，只检查本地策略。获得本次写入授权并核实目标和影响范围后才可设为 `false`。超时后先核实结果，避免重复执行

结构变更需单独核实影响和回退能力。各服务的限制见[达梦写入](../../dm-mcp/README.md#写入限制)、[Redis 命令](../../redis-mcp/README.md#命令权限)和 [TDengine](../../taos-mcp/README.md)
