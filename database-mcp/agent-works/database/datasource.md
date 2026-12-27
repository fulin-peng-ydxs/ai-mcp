# 数据源与权限

[数据库入口](../../README.md) · [注册与验证](registration.md)

以下命令在 `~/ai-mcp/database-mcp` 执行

## 选择数据源

两端在任意项目中均可访问本机启用的数据源。执行 `python3 scripts/datasources.py list` 查看类型、ID、启用状态和写入开关。对照[本机配置](#本机配置)与目标环境的生效配置，核对地址、端口、库或模式、账号及权限。项目名相同不能证明连接目标一致

## 新增或复用连接

目标、账号和权限均匹配时复用已有数据源。需要新增时，用[管理脚本](../../scripts/datasources.py)创建只读数据源。将 Shell 变量 `engine` 设为[服务目录](catalog.md)中的类型标识，`source` 设为新数据源 ID，按对应服务说明准备输入文件

```sh
python3 scripts/datasources.py add "$engine" "$source" < "$HOME/private/connection.json"
python3 scripts/datasources.py check
```

- 输入文件仅含 `connection` 和 `password`。通过受保护的标准输入传递凭据，避免写进命令行或仓库
- `check` 校验本机配置和密钥文件，不连接数据库

## 本机配置

| 相对路径 | 内容 |
| --- | --- |
| `config/<类型>/<ID>.json` | 连接参数、`enabled` 和 `policy`。设置 `enabled=false` 停用 |
| `secrets/<类型>/<ID>.json` | 明文 `password` |

数据源 ID 长度为 1 至 80 个字符，限小写字母、数字、短横线和下划线，以字母或数字开头

目录权限设为 `0700`，文件设为 `0600`。修改时在同一目录原子替换，重新执行 `check`，确认私有文件符合 [Git 忽略规则](../../../.gitignore)且未被追踪。新请求读取最新配置

## 写入与查询

每个数据源独立配置 `policy`。用独立的最小权限账号隔离环境，语句过滤不能代替数据库授权

| 字段 | 作用 |
| --- | --- |
| `tools` | 限制可调用的业务工具 |
| `writable`、`writes` | 写入总开关默认关闭。开启后仍须逐项允许写入操作 |
| `queries`、`forbidden` | 允许的 SQL 查询类型与禁止关键字，使用大写 |
| `maxQueryRows` | 查询返回行数上限，默认 1000 |

写操作默认 `dry_run=true`，只检查本地策略。获得本次写入授权并核实目标和影响范围后才可设为 `false`。超时后先核实结果，避免重复执行

结构变更需单独核实影响和回退能力
