# 数据库服务注册与验证

[构建与测试](../../README.md#构建与测试) · [数据源与权限](datasource.md)

先完成构建并配置数据源。以下命令均在 `~/ai-mcp/database-mcp` 执行，示例使用项目 `my-app` 和达梦数据源 `dev-a`

| 宿主 | 注册范围 | 数据源可见性 |
| --- | --- | --- |
| Codex | 每种服务全局注册一次 | 默认可见全部启用源。仅建立项目映射不会限制全局服务 |
| Claude Code | 每个项目按需注册各类型服务 | 启动参数 `--project` 限定项目，每次调用复核绑定 |

## Codex

[注册脚本](../../scripts/register_codex.py)按类型定位启动脚本，默认只预览。加 `--register` 仅补充缺失的注册，不启动服务

```sh
python3 scripts/register_codex.py dm
python3 scripts/register_codex.py dm --register
```

同名同入口时保留原有参数、权限和启停状态。`unchanged` 仅表示无需写入。名称或入口冲突时先核对已有注册，新增后重连 Codex

## Claude Code

[注册脚本](../../scripts/register_claude.py) 在业务项目根目录调用 Claude CLI，使用 `local` 作用域写入本机 `~/.claude.json`，遇到冲突停止

```sh
python3 scripts/register_claude.py my-app dm --register
```

默认追加 `--read-only`。已有明确授权、需要按数据源策略开放写入时，注册和检查均加 `--allow-writes-by-policy`。该选项不会修改数据源策略

## 实际读取

两端先比对可见 ID 和写入开关，再对所选目标做只读调用。`--source` 指定单个启用源，`--all` 选择范围内全部启用源，必须二选一。停用、未绑定或未找到的指定源不会回退到全量

| 检查方式 | 命令 |
| --- | --- |
| Codex 单源 | `python3 scripts/verify_databases.py --engine dm --source dev-a` |
| Codex 所有数据库服务 | `python3 scripts/verify_databases.py --all` |
| Claude 单源 | `python3 scripts/register_claude.py my-app dm --check --source dev-a` |
| Claude 项目内全部 DM | `python3 scripts/register_claude.py my-app dm --check --all` |

[Codex 验证](../../scripts/verify_databases.py) 通过[共用客户端](../../../shared/codex_client.py)连接 app-server 并调用已注册工具。Claude 先核对 CLI 的连接状态、本地作用域、启动路径和参数，再按注册参数直接调用 STDIO。两种验证都不发起模型对话

SQL 数据源检查连接、元数据、字段和查询结果。空库缺少可验证对象时会报告 `empty_metadata`。Redis 用随机键验证读取和扫描。出现范围或权限不符时，检查注册参数、项目绑定、启用状态及客户端是否已重连
