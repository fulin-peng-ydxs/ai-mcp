# 数据库服务注册与验证

[构建与测试](../../README.md#构建与测试) · [数据源与权限](datasource.md)

先完成构建并配置数据源。在 `~/ai-mcp/database-mcp` 执行以下命令前，将 Shell 变量 `engine` 设为[服务目录](catalog.md)中的类型标识。验证单源时还需将 `source` 设为已启用的数据源 ID

## 全局注册

每个宿主按类型全局注册一次，使用同一份无参数启动脚本。新增同类数据源无需重新注册

| 宿主 | 注册位置 |
| --- | --- |
| Codex | `~/.codex/config.toml` 的 `mcp_servers` |
| Claude Code | `~/.claude.json` 顶层 `mcpServers`，通过 Claude CLI 写入 `user` 作用域 |

[注册脚本](../../scripts/register.py)默认只预览。确认后在相应命令末尾加 `--register` 补充缺失项，再重连宿主

```sh
python3 scripts/register.py --host codex "$engine"
python3 scripts/register.py --host claude "$engine"
```

注册不启动服务。`unchanged` 表示全局入口已存在，保留原有启停和审批设置。同名入口、参数或别名冲突时先核对原配置

## 只读验证

[验证脚本](../../scripts/verify_databases.py)先比对可见 ID 和写入开关，再逐源检查连接、策略和读取结果。用 `--engine` 限定类型，配合 `--source` 指定单源或 `--all` 检查该类型全部启用源。仅用 `--all` 时检查全部服务

```sh
python3 scripts/verify_databases.py --host codex --engine "$engine" --source "$source"
python3 scripts/verify_databases.py --host claude --engine "$engine" --all
python3 scripts/verify_databases.py --host claude --all
```

- Codex 通过[共用客户端](../../../shared/codex_client.py)连接 app-server 并调用工具
- Claude 在数据库工程目录核对 CLI 连接、用户作用域和启动命令，再通过相同入口直连 STDIO。若某个项目行为不同，在该目录运行 `claude mcp get "${engine}-mcp"`，检查是否有同名配置覆盖用户注册
- 两端均不发起模型对话。出现 `empty_metadata` 表示找不到用于验证的表，未完成字段检查和查询
