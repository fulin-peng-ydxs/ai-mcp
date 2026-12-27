# 语雀只读适配器

[首次安装](../../README.md#首次安装) · [通用排障](../../README.md#排障) · [语雀接口](../../extension/adapters/yuque.mjs) · [正文解析](../../presenters/yuque.py)

在 Codex 中可以直接说「在我的产品知识库搜索‘交付清单’，读取第一篇命中文档并附原文链接」。同名知识库用 ID 区分

## 账号与范围

- 在安装扩展的 Chrome 用户配置中登录[语雀](https://www.yuque.com/dashboard/books)。参照[配置示例](../../examples/adapters.json)，将 `yuque.owner` 设为个人主页路径中的登录名
- 只读个人书架中的知识库，不支持团队空间和写入。响应中的库或任一文档归属不符时整批拒绝
- 使用语雀网页接口，无需 OpenAPI Token

## 六个工具

| 工具 | 参数与结果 |
| --- | --- |
| `yuque_health_check` | 无参数，校验登录账号，仅返回登录状态 |
| `yuque_list_books` | 返回分组名、库名、ID、短路径及文档数量 |
| `yuque_get_toc` | `book_id`，按 `uuid` 和 `parent_uuid` 还原有序目录，文档也可能有子节点 |
| `yuque_list_docs` | `book_id`，用 `id`、`slug` 关联目录，`total_source` 标记总数来源 |
| `yuque_search_docs` | `book_id`、`q`，可选 `page` 从 1 开始。按库搜索标题与正文，返回命中文档标识和标题 |
| `yuque_get_doc` | `book_id`、`slug`，建议同时传 `doc_id`。返回文本、卡片数量、更新时间及链接 |

## 分页与完整性

- 书架、目录和文档列表默认每次 50 条，最多 100 条。正文默认每次 8000 字符，最多 20000 字符。把 `next_offset` 作为下次 `offset`，直到返回 `null`。每次重新读取，分段时留意更新时间
- `complete` 描述文档列表整批数据的完整性。总数未知、数量不符或 ID 重复时 `complete=false`
- `total_source=book` 表示总数取自书架。无法确定时返回 `total=null`、`total_source=unknown`
- Lake 正文保留折叠内容和常见代码块。图片、附件及未知卡片用占位符表示，不下载外部资源

## 验证

在 `~/ai-mcp/browser-mcp` 运行[验证脚本](../../scripts/verify_yuque.py)。脚本通过[共用客户端](../../../shared/codex_client.py)调用 Codex 已注册的服务，读取真实账号，仅输出状态和统计

| 检查范围 | 命令 |
| --- | --- |
| 登录与书架 | `python3 scripts/verify_yuque.py` |
| 六个工具及双客户端独立连接 | `python3 scripts/verify_yuque.py --dual --book '知识库名称' --query '关键词'` |

完整验证选择名称唯一、目录节点和文档均不超过 100 条的个人库。关键词应命中目录中有可读正文的文档
