# 浏览器适配器开发

[框架入口](../../README.md)

在 `~/ai-mcp/browser-mcp` 执行。新增系统复用已注册的扩展和服务

## 适配接口

在 [extension/adapters](../../extension/adapters/) 新建 `<系统标识>.mjs`，系统标识匹配 `[a-z][a-z0-9_]{0,47}`

模块默认导出包含下列字段和方法的对象。[工单示例](../../examples/tickets.mjs)使用保留域名，仅供测试

构建时会执行模块，运行时各模块共用扩展权限。接入前审查代码、新增站点权限和接口用途，只允许无副作用的读取。涉及写入、跨域跳转或额外认证时另行评估

| 字段 | 约定 |
| --- | --- |
| `base` | 固定的单站点 HTTPS 前缀，以 `/` 结尾 |
| `tools` | 用 [`tool`](../../extension/framework.mjs) 声明参数。框架添加系统标识前缀和 `health_check`，重名会使构建失败 |
| `identify(get)` | 返回稳定的非空账号标识。每次读取前与 `owner` 比对 |
| `execute({tool,args,account,get})` | 校验资源归属，调用固定相对路径，返回必要字段。复杂响应可在 `presenters/<系统标识>.py` 实现 `present(name, data, args)`，由[适配器加载器](../../adapter.py)按需调用 |

[请求封装](../../extension/framework.mjs) 只支持 HTTPS GET 和 JSON，拒绝任意网址、重定向和自定义请求头。路径变量须校验，查询参数交给 `get` 编码。单次工具调用的浏览器请求共用 20 秒，单个响应上限 8 MiB，本机请求上限 16 KiB

## 构建与验证

| 范围 | 命令 |
| --- | --- |
| 生成站点权限、路由和工具清单 | `node build.mjs` |
| 核对生成文件与适配器定义 | `node build.mjs --check` |
| 模拟站点和请求校验 | `node --test tests/*.test.mjs` |
| STDIO、扩展通信与结果解析 | `python3 -B -m unittest discover -s tests` |

核对生成的[站点权限](../../extension/manifest.json)、[路由](../../extension/registry.mjs)和[工具清单](../../catalog.json)。重新加载原扩展，登录新站点，绑定账号并重连 MCP。验证健康检查、业务读取、账号不符和越界拒绝

在 `agent-works/adapters/` 新增 `<系统标识>.md`，说明账号取值、访问范围、工具用法和验证方法。在[系统目录](catalog.md)登记标识和文档链接
