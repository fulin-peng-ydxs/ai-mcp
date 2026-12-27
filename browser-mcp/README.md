# 浏览器登录态 MCP

[系统目录](agent-works/adapters/catalog.md) · [接入新系统](agent-works/adapters/development.md) · [排障](#排障)

`browser-mcp` 通过共用的 Chrome 扩展访问已登录网站。各系统使用独立的工具前缀，默认只读

扩展在后台调用站点接口。需要同源页面的图片上传会使用当前窗口中的独立后台标签组。只使用已授权的 Chrome 用户配置，操作前核对站点、绑定账号和资源归属。登录 Cookie 由 Chrome 携带，禁止导出。写入时扩展通过 `cookies` 权限读取适配器指定的防伪校验值，仅发送到对应站点

## 首次安装

环境为 macOS、Chrome 116 以上、Python 3.11 以上。构建和测试需要 Node.js 18 以上。[启动脚本](run.sh) 和[本机通信程序](native.py) 使用 `/usr/local/bin/python3`，STDIO 运行只依赖 Python 标准库

1. 构建扩展并[注册本机通信程序](install_host.py)

   ```sh
   cd ~/ai-mcp/browser-mcp
   node build.mjs
   python3 install_host.py
   ```

2. 只在一个 Chrome 用户配置中打开 `chrome://extensions/`，开启开发者模式，点击「加载未打包的扩展程序」，选择 [extension](extension/) 目录，核对站点权限并登录目标网站
3. 从[系统目录](agent-works/adapters/catalog.md)查找系统标识和账号取值，创建 `state/adapters.json`。将下列占位符替换为实际值，每个系统配置一项，至少启用一项。目录权限设为 `0700`，文件权限设为 `0600`

   ```json
   {
     "<系统标识>": { "enabled": true, "owner": "<账号标识>" }
   }
   ```

4. 在 Codex 注册服务并重连

   ```sh
   codex mcp add browser-mcp -- "$PWD/run.sh"
   ```

5. 保持 Chrome 运行，在 Codex 调用 `<系统标识>_health_check`。返回 `logged_in=true` 表示当前登录账号与绑定一致

## 配置变更

| 需要做什么 | 操作 |
| --- | --- |
| 更新扩展 | 构建后运行 [`python3 scripts/reload_extension.py`](scripts/reload_extension.py)，脚本经本机连接重载并核对版本。重载会使预览失效，工具清单变更后重连 MCP。旧版不支持时在 `chrome://extensions/` 重新加载 |
| 允许或撤销写入 | 在 `state/adapters.json` 对应系统下用 `write_tools` 列出允许提交的工具名，不带系统前缀。省略或设为空数组时只能预览。每次提交由[本机通信程序](native.py)核对最新配置 |
| 切换账号 | 获得授权后，在装有扩展的 Chrome 中登录目标账号，更新 `owner` 并重连 MCP |
| 停用一个系统 | 设 `enabled=false` 并重连。若全部停用，在 Codex 禁用服务 |
| 移除站点权限 | 移除相应配置和适配器，重新构建并加载扩展。移除最后一个站点时卸载扩展并禁用服务 |

Codex 为每条 STDIO 连接启动一个[服务进程](server.py)，输入关闭时退出。各进程通过 `state/reader.sock` 共用 Chrome 启动的本机通信程序，请求依次处理

## 排障

| 现象 | 检查项 |
| --- | --- |
| 启动失败或工具缺失 | 检查 Python 路径、配置权限、启用项和工具清单。启用项和账号在启动时读取，重连后仍未更新可新开会话 |
| `bridge_offline` | 检查 Chrome 与扩展，点击扩展图标重连。仍失败时按[注册脚本](install_host.py)中的 `HOST` 在 `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/` 找到同名 JSON 文件，核对程序路径和执行权限 |
| `unknown_adapter`、`adapter_mismatch` | 重新构建并加载扩展，核对系统标识 |
| `login_required`、`account_changed` | 停止操作，核对 Chrome 用户配置与登录账号，不自动改绑 |
| `out_of_scope` | 重新列出当前账号可访问的资源，核对目标 ID 和归属 |

本机套接字和账号配置对同一 macOS 用户的其他进程可见。工具结果会进入调用方会话，仅向可信客户端开放写入能力
