# 数据库服务目录

按目标数据库选择类型。打开服务说明查看连接字段、工具参数和操作限制

| 数据库 | 类型 | 服务说明 | 只读验证内容 |
| --- | --- | --- | --- |
| 达梦 | `dm` | [dm-mcp](../../dm-mcp/README.md) | 表和视图、字段、常量查询 |
| Redis | `redis` | [redis-mcp](../../redis-mcp/README.md) | 连通性、随机键的有效期、读取与扫描 |
| TDengine | `taos` | [taos-mcp](../../taos-mcp/README.md) | 普通表与超级表、字段、当前数据库 |

[配置数据源](datasource.md#新增或复用连接)和[注册服务](registration.md#全局注册)使用类型标识。服务名用于在宿主中查找已注册的工具
