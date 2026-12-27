# 数据库 MCP

[服务目录](agent-works/database/catalog.md) · [数据源与权限](agent-works/database/datasource.md) · [注册与验证](agent-works/database/registration.md)

Codex 和 Claude Code 按数据库类型共用同一套查询和写入工具。每条 STDIO 连接对应一个 Java 进程，同类数据源共用该进程，单次操作完成后释放数据库连接

[mcp-core](mcp-core/) 维护协议、数据源加载和通用权限检查。各服务维护对应的连接和命令实现

## 使用已有连接

先[核对数据源](agent-works/database/datasource.md#选择数据源)，再用 `list_datasources` 确认目标 ID 和写入开关。两端按同一份数据源策略逐次检查权限

其他工具都要用 `datasource` 指定 ID，包括检查连接的 `health_check`。连接失败时保留原配置，不自行切换环境或删除数据源

## 构建与测试

首次使用或修改 Java 源码后执行以下命令，再重连服务。需 JDK 8、Maven 和 Python 3.11 以上版本。离线构建需提前备齐[本机依赖](scripts/database.sh)和对应数据库驱动

```sh
cd ~/ai-mcp/database-mcp
mvn -o -llr package
python3 -B -m unittest discover -s tests
```
