# 浏览器登录态 MCP

[语雀工具与用法](agent-works/adapters/yuque.md) · [接入新系统](agent-works/adapters/development.md) · [排障](#排障)

`browser-mcp` 通过共用的 Chrome 扩展读取已登录网站。保持 Chrome 运行，在 Codex 调用 `yuque_health_check` 即可检查语雀连接

只使用已授权的 Chrome 用户配置。读取前核对站点、绑定账号和资源归属。Cookie 由浏览器携带，禁止导出

## 首次安装

环境为 macOS、Chrome 116 以上、Python 3.11 以上。构建和测试需要 Node.js 18 以上。[启动脚本](run.sh) 和[本机通信程序](native.py) 使用 `/usr/local/bin/python3`，STDIO 运行只依赖 Python 标准库

1. 构建扩展并[注册本机通信程序](install_host.py)。本页命令均在工程目录执行

   ```sh
   cd ~/ai-mcp/browser-mcp
   node build.mjs
   python3 install_host.py
   ```

2. 只在一个 Chrome 用户配置中打开 `chrome://extensions/`，开启开发者模式，点击「加载未打包的扩展程序」，选择 [extension](extension/) 目录，核对站点权限并登录目标网站
3. 按[配置示例](examples/adapters.json)创建 `state/adapters.json`。目录权限设为 `0700`，文件设为 `0600`。至少启用一个系统，`owner` 填该系统的账号标识，参见[语雀示例](agent-works/adapters/yuque.md#账号与范围)
4. 在 Codex 注册服务并重连

   ```sh
   codex mcp add browser-mcp -- "$PWD/run.sh"
   ```

## 配置变更

| 需要做什么 | 操作 |
| --- | --- |
| 切换账号 | 获得授权后，在装有扩展的 Chrome 中登录目标账号，更新 `owner` 并重连 MCP |
| 停用一个系统 | 设 `enabled=false` 并重连。若全部停用，在 Codex 禁用服务 |
| 移除站点权限 | 移除相应配置和适配器，重新构建并加载扩展。移除最后一个站点时卸载扩展并禁用服务 |

Codex 为每条 STDIO 连接启动一个[服务进程](server.py)，输入关闭时退出。各进程通过 `state/reader.sock` 共用 Chrome 启动的本机通信程序，请求依次处理

## 排障

| 现象 | 检查项 |
| --- | --- |
| 启动失败或工具缺失 | 检查 Python 路径、配置权限、启用项和工具清单。配置在启动时读取，重连后仍未更新可新开会话 |
| `bridge_offline` | 检查 Chrome 与扩展，点击扩展图标重连。仍失败时检查 `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/local.yuque.reader.json` 中的程序路径和程序执行权限 |
| `unknown_adapter`、`adapter_mismatch` | 重新构建并加载扩展，核对系统名 |
| `login_required`、`account_changed` | 停止读取，核对 Chrome 用户配置与登录账号，不自动改绑 |
| `out_of_scope` | 重新列出当前账号可访问的资源，核对目标 ID 和归属 |

本机套接字和账号配置对同一 macOS 用户的其他进程可见。工具结果会进入调用方会话，按需读取私有资料
