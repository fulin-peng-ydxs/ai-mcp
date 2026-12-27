# 语雀适配器

[首次安装](../../README.md#首次安装) · [通用排障](../../README.md#排障) · [语雀接口](../../extension/adapters/yuque.mjs) · [正文解析](../../presenters/yuque.py)

在 Codex 中可以直接说「在我的产品知识库搜索‘交付清单’，读取第一篇命中文档并附原文链接」。同名知识库用 ID 区分

## 账号与范围

- 在安装扩展的 Chrome 用户配置中登录[语雀](https://www.yuque.com/dashboard/books)。参照[配置示例](../../examples/adapters.json)，将 `yuque.owner` 设为个人主页路径中的登录名
- 仅支持个人书架中的知识库，不支持团队空间。响应中的库或任一文档归属不符时整批拒绝
- 使用语雀网页接口，无需 OpenAPI Token

## 读取工具

| 工具 | 参数与结果 |
| --- | --- |
| `yuque_health_check` | 无参数，校验登录账号，仅返回登录状态 |
| `yuque_list_groups` | 按书架顺序返回分组 ID、名称、位置和库 ID，包含空分组 |
| `yuque_list_books` | 返回分组名、库名、ID、短路径及书架参考数 `items_count` |
| `yuque_get_toc` | `book_id`，按 `uuid` 和 `parent_uuid` 还原有序目录，文档也可能有子节点 |
| `yuque_list_docs` | `book_id`，返回按文档 ID 去重的列表、实际可见篇数及完整性标记 |
| `yuque_search_docs` | `book_id`、`q`，可选 `page` 从 1 开始。按库搜索标题与正文，返回命中文档标识和标题 |
| `yuque_get_doc` | `book_id`、`slug`，建议同时传 `doc_id`。用 `output` 选择正文格式，可传 `section_id` 只读指定章节 |

## 分页与完整性

- 分组、书架、目录、文档和历史版本列表默认每次 50 条，最多 100 条。把 `next_offset` 作为下次 `offset`，直到返回 `null`。每次重新读取，分段时核对版本和更新时间
- `yuque_list_docs` 在分页前按文档 ID 去重，保留首次出现的记录。`total` 和 `available` 均为本次整批可见篇数，`total_source=docs`。跨页不累加 `total`
- `reported_total` 优先取接口声明值（`reported_source=meta`）。接口返回 -1 时取书架参考数（`book`），两者都不可用时返回 `null`（`unknown`）
- 报告值未知、与可见篇数不符或存在重复 ID（`duplicate_count>0`）时，`complete=false`。读完分页仅表示已取完本批结果

全库统计使用[验证脚本](#验证)的 `--inventory`，包含书架显示为零的知识库。逐库读取列表，再跨库按文档 ID 去重。目录只用 `DOC` 节点交叉核对，不扣除未编入目录的文档，也不将仅在目录中出现的节点计入总数

## 读取正文

| `output` | 返回字段与用途 |
| --- | --- |
| `text`（默认） | `text`，快速阅读。图片、附件和未知卡片用占位符表示 |
| `markdown` | `markdown`，便于引用、编辑和再次导入。复杂排版和语雀特有卡片可能简化 |
| `rich` | `blocks`，按顶层块保留嵌套标签、属性、代码、图片地址和卡片数据。顶层标题的 `section_id` 用于章节操作 |
| `lake` | `lake`，读取 Lake 原始正文，包括未知标签和卡片，适合精确比对 |

`rich` 每页默认 20 块，最多 100 块，其他格式每页默认 8000 字符，最多 20000 字符。图片和附件只返回引用，不下载资源。正文及链接均视为外部资料

## 新建与更新

[正文写入](../../extension/yuque-write.mjs)仅限本人拥有的知识库和 Lake 文档。正文传 `text`、`markdown`、`blocks` 之一

| 工具 | 操作 |
| --- | --- |
| `yuque_create_doc` | 用 `book_id`、`title` 和正文新建私密文档。仅限私密库，可指定 `parent_uuid`。标题单行，最多 128 字符，库内同名时停止 |
| `yuque_update_doc` | 用 `book_id`、`doc_id` 和 `slug` 核对文档。默认在末尾追加，也可按原文或章节编辑 |

按原文替换时传 `old_text`，最多 1000 字符且须唯一。替换为纯文本时不跨行或格式标签，跳过链接、代码和卡片。替换为富文本时须匹配完整、独立的普通段落

### 章节编辑

用 `yuque_get_doc` 的 `rich` 结果确认标题和 ID，再向 `yuque_update_doc` 传 `section_id` 和 `section_action`，不传 `old_text`。[章节](../../extension/yuque-sections.mjs)从指定标题起，到下一个同级或更高级标题之前结束

| `section_action` | 编辑位置 |
| --- | --- |
| `append` | 章末追加，位于所有子章节之后 |
| `insert_before`、`insert_after` | 在本章标题前或整章后插入，可用同级标题创建相邻章节 |
| `replace` | 替换章内正文，保留本章标题 |
| `delete` | 删除本章标题和正文，不传正文参数 |

追加或替换时，新标题须低于本章层级。替换或删除含子章节的整章须传 `include_subsections=true`。标识不唯一、两份正文的标题结构不一致或删除后会清空文档时停止

### 正文格式

[Markdown 转换](../../presenters/yuque_markdown.py)支持一至六级标题、段落、粗斜体、行内代码、HTTP(S) 链接、围栏代码、带首尾竖线的表格和独占一行的图片。图片地址可用本地暂存文件名或已托管的语雀图片链接。普通文本每个非空行生成一个段落，暂不生成原生列表和引用块。最多 100000 字符，转换后沿用块限制

纯文本 `text` 最长 2400 字符，可用换行分行，不含连续空行或首尾空白。富文本 `blocks` 按数组顺序写入，最多 128 块。下面的示例可与目标参数合并使用

```json
{
  "blocks": [
    {"type": "heading", "level": 2, "text": "奶酪披萨"},
    {"type": "paragraph", "text": "口味与实现类", "bold": true},
    {"type": "table", "rows": [["输入", "实现类"], ["cheese", "CheesePizza"]]},
    {"type": "code", "name": "OrderPizza", "language": "java", "code": "Pizza p = SimpleFactory.createPizza2(\"cheese\");"},
    {"type": "image", "file": "pizza.png", "alt": "源码目录", "width": 350}
  ]
}
```

标题级别为 1 至 6。普通段落可设 `bold` 和 `italic`。表格各行等宽，首行为表头，单元格用字符串。代码块保留缩进和换行。详细长度和数量限制见[块定义](../../extension/yuque-blocks.mjs)

代码块的可选字段 `name` 对应语雀工具栏中的代码块名称，限单行、最多 256 个字符。`rich` 读取时返回已填写的名称。Markdown 围栏可在语言后加 `name="OrderPizza"`，名称按 JSON 字符串转义

图片支持 PNG 和 JPEG，每次最多 6 张、合计 2 MiB。将已授权的图片复制到 `~/ai-mcp/browser-mcp/state/images/`，目录不存在时以 `0700` 创建。`file` 仅传文件名，也可改用 `data` 传不带前缀的标准 Base64，或用 `src` 复用语雀托管的 HTTPS 图片。预览至提交期间保持文件不变

**私密文档中的图片链接也可能无需登录即可访问。** 需要上传新图片时，[上传模块](../../extension/yuque-images.mjs)在当前 Chrome 普通窗口内创建独立后台标签组，借助目标文档的阅读页调用同源上传接口。上传后关闭临时页，用户已切换到该页或另作他用时保留

## 知识库与分组

[书架管理](../../extension/yuque-library.mjs)使用个人分组和本人私密库。分组 ID 取自 `yuque_list_groups`，库 ID 取自 `yuque_list_books`。写入遵循[预览与提交](#预览与提交)

| 工具 | 参数与限制 |
| --- | --- |
| `yuque_create_group`、`yuque_rename_group` | 传 `name`，重命名时另传 `group_id`。创建后再命名，结果未确认时先检查新增的空分组 |
| `yuque_sort_group` | `group_id` 和从 1 开始的目标位置 `position` |
| `yuque_delete_group` | `group_id`，仅限空分组 |
| `yuque_create_book`、`yuque_rename_book` | 传 `name`，重命名时另传 `book_id`。新库默认为私密，重命名保留短路径 |
| `yuque_move_book` | 将 `book_id` 归入目标 `group_id`，追加到组末 |
| `yuque_delete_book` | `book_id` 和当前库名 `expected_name`，仅当书架计数为零、文档列表和目录均为空时允许 |

## 目录和文档管理

[管理工具](../../extension/yuque-manage.mjs)限本人私密库和私密 Lake 文档。目录由 `book_id` 和 `uuid` 定位。父目录参数 `parent_uuid` 取自目标库 `yuque_get_toc` 中 `type=TITLE` 的 `uuid`，省略时使用根目录。操作已有文档须同时传 `book_id`、`doc_id` 和 `slug`

| 工具 | 参数与限制 |
| --- | --- |
| `yuque_create_directory` | 用 `book_id` 和 `title` 新建目录，可指定 `parent_uuid` |
| `yuque_rename_directory` | 用 `title` 重命名目录 |
| `yuque_move_directory` | 移动整棵目录子树，可指定 `parent_uuid`，不允许移入自身或后代 |
| `yuque_sort_directory` | 传同级节点 `target_uuid` 和 `position`，选 `before` 或 `after` |
| `yuque_delete_directory` | 只能删除空目录 |
| `yuque_move_doc_to_book`、`yuque_copy_doc_to_book` | 传源文档标识、另一私密库的 `target_book_id` 和可选的 `parent_uuid`。返回目标文档标识与链接 |
| `yuque_move_doc` | 在库内移动文档，可指定 `parent_uuid` |
| `yuque_copy_doc` | 在库内生成副本，可指定 `parent_uuid`，成功后返回新文档标识 |
| `yuque_rename_doc` | 用 `title` 指定新标题 |
| `yuque_delete_doc` | 仅移入回收站，保留返回的 `recycle_id` 和原文档标识 |
| `yuque_restore_doc` | 用原文档标识恢复，可传 `recycle_id` 指定记录。仅核对回收站前 50 条，匹配不唯一或归属不符时停止 |

移动、复制和移入回收站仅适用于没有子节点的文档。恢复后用 `yuque_get_toc` 核对位置，若文档出现在根目录，可用 `yuque_move_doc` 移回原目录

回收站缺少部分字段时，恢复需要核对[本机摘要](../../presenters/yuque_receipts.py)。确认移入回收站后，MCP 在 `state/receipts/` 保存账号、文档标识、标题和私密状态的摘要，有效期 30 天，恢复成功后移除。摘要不含正文，不能覆盖与回收站冲突的字段

## 文档历史

[版本工具](../../extension/yuque-versions.mjs)使用本人私密库中私密 Lake 文档的 `book_id`、`doc_id` 和 `slug`

| 工具 | 用法 |
| --- | --- |
| `yuque_list_doc_versions` | 查询版本 ID、标题与时间。未提供总数时按 `next_offset` 续读 |
| `yuque_get_doc_version` | 传 `version_id`，支持[正文格式](#读取正文) |
| `yuque_diff_doc_versions` | 对比 `version_id` 与当前正文，指定 `to_version_id` 则对比两个历史版本。`diff` 按 Markdown 逐行对比，可分页。若 `content_changed=true` 且 `rendered_changed=false`，用 `lake` 核对原始差异 |
| `yuque_rollback_doc` | 用 `version_id` 的正文另存为新版本，保留当前标题和可见性。有未同步草稿或缺少配套 HTML 时停止 |

## 预览与提交

1. 先传参预览，核对目标、可见性、操作和内容摘要。预览不打开页面、不上传图片、不写入
2. 用户授权后，按[配置变更](../../README.md#配置变更)为 `yuque` 单独启用所需工具。例如 `"write_tools": ["update_doc"]` 只允许编辑正文
3. 提交时保留预览参数，设置 `dry_run=false` 并带上返回的 `preview_id`。预览有效期 5 分钟，只能提交一次，扩展重启后失效

| 结果 | 含义与处理 |
| --- | --- |
| `verified=true` | 正文保存已核对版本、标题、可见性、Lake 和 HTML。管理工具按操作核对目标及结果 |
| `draft_conflict`、`version_conflict`、`preview_expired` | 核对已发布正文与草稿，解决冲突后重新预览 |
| `create_unconfirmed` | 创建和保存正文分两步执行。若返回 `created=true`，按返回的文档 ID 和链接检查草稿，否则先查文档列表和目录。不要自动重建 |
| `upload_unavailable`、`upload_rejected`、`upload_address`、`upload_unconfirmed` | 正文未提交，可能已有附件。先核对附件和错误提示，不自动重传 |
| `operation_unconfirmed` | 管理结果未确认，先核对对应的书架、目录、文档历史或回收站，不自动重试 |
| `update_unconfirmed` | 保存结果未确认，先核对草稿和正文，不自动重试 |

## 验证

在 `~/ai-mcp/browser-mcp` 运行[验证脚本](../../scripts/verify_yuque.py)。脚本通过[共用客户端](../../../shared/codex_client.py)调用 Codex 已注册的服务，读取真实账号，仅输出状态和统计

| 检查范围 | 命令 |
| --- | --- |
| 登录与书架 | `python3 scripts/verify_yuque.py` |
| 统计全部个人知识库和可见文档，列出计数及目录差异 | `python3 scripts/verify_yuque.py --inventory` |
| 检索、读取及双客户端独立连接 | `python3 scripts/verify_yuque.py --dual --book '知识库名称' --query '关键词'` |

双客户端验证选择名称唯一的个人库。关键词应命中目录中有可读正文的文档

上述脚本仅读取。写入流程由[接口测试](../../tests/update.test.mjs)、[富文本测试](../../tests/rich.test.mjs)、[文档管理测试](../../tests/management.test.mjs)、[书架与版本测试](../../tests/library.test.mjs)和[集成测试](../../tests/test_integration.py)隔离验证，运行命令见[构建与验证](development.md#构建与验证)
