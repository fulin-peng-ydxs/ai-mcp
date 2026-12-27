# 浏览器适配器开发

[框架入口](../../README.md)

在 `~/ai-mcp/browser-mcp` 执行。新增系统复用已注册的扩展和服务

## 适配接口

在 [extension/adapters](../../extension/adapters/) 新建 `<系统标识>.mjs`，系统标识匹配 `[a-z][a-z0-9_]{0,47}`

模块默认导出包含下列字段和方法的对象。[工单示例](../../examples/tickets.mjs)使用保留域名，仅供测试

构建时会执行模块，运行时各模块共用扩展权限。接入前审查代码、新增站点权限和接口用途，涉及写入、跨域跳转或额外认证时单独评估

| 字段 | 约定 |
| --- | --- |
| `base` | 固定的单站点 HTTPS 前缀，以 `/` 结尾 |
| `tools` | 用 [`tool` 和 `writeTool`](../../extension/framework.mjs) 分别声明读取和写入工具。框架添加系统标识前缀和 `health_check`，重名会使构建失败 |
| `csrfCookie` | 写入接口所需的防伪 Cookie 名。声明后构建会加入 `cookies` 权限，该权限覆盖扩展获准访问的所有站点 |
| `uploadPage` | 需要同源上传时声明路径和专用查询标记。构建时注册对应的 `<系统标识>-upload.js` 和 `tabGroups` 权限。脚本仅处理本扩展的指定上传请求 |
| `identify(get)` | 返回稳定的非空账号标识。每次调用前与 `owner` 比对 |
| `execute({tool,args,account,get,write,signal,deadline,writeContext,writeAllowed})` | 校验资源归属，调用固定相对路径，返回必要字段。复杂响应可在 `presenters/<系统标识>.py` 实现 `present(name, data, args)`，请求预处理可实现 `prepare(name, args)`，由[适配器加载器](../../adapter.py)按需调用 |

[请求封装](../../extension/framework.mjs)使用 `get(path, params)` 查询，使用 `write(method, path, payload)` 以 POST、PUT 或 DELETE 提交 JSON。校验路径变量，禁止由调用方指定网址、方法或请求头。单次调用共用 20 秒，单个响应上限 8 MiB，本机请求上限 4 MiB，超过 1 MiB 的消息由[本机通信程序](../../native.py)分段发送

写入工具默认只预览。框架仅在[本机写入权限](../../README.md#配置变更)有效且提交参数包含 `dry_run=false` 和 `preview_id` 时提供 `write`。适配器负责绑定预览与操作、校验版本、执行写入并回读。仅在结果一致时返回 `verified=true`，无法确认时说明已完成的步骤，禁止自动重试写入

需要跨调用核对操作结果时，可在同一 Python 模块实现 `after_write(name, owner, data)` 和 `write_context(name, owner, args)`。前者仅处理已核验的提交结果，后者由本机通信程序在权限校验后读取本机记录，结果通过 `writeContext` 传给适配器。客户端不能指定该字段

## 构建与验证

| 范围 | 命令 |
| --- | --- |
| 生成站点权限、路由和工具清单 | `node build.mjs` |
| 核对生成文件与适配器定义 | `node build.mjs --check` |
| 模拟站点和请求校验 | `node --test tests/*.test.mjs` |
| STDIO、扩展通信与结果解析 | `python3 -B -m unittest discover -s tests` |

核对生成的[站点权限](../../extension/manifest.json)、[路由](../../extension/registry.mjs)和[工具清单](../../catalog.json)。按[配置变更](../../README.md#配置变更)更新扩展，登录新站点，绑定账号并重连 MCP。验证健康检查、业务读取、账号不符和越界拒绝

在 `agent-works/adapters/` 新增 `<系统标识>.md`，说明账号取值、访问范围、工具用法和验证方法。在[系统目录](catalog.md)登记标识和文档链接
