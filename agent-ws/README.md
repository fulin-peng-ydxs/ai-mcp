# agent-ws · Codex 任务调度

[消息协议](agent-works/dispatch/protocol.md) · [连接配置与故障恢复](agent-works/dispatch/operations.md) · [联调与测试](agent-works/dispatch/testing.md)

`agent-ws` 主动连接 WebSocket 服务端，把任务存入本机队列。[调度脚本](dispatch.js) 在 Codex 桌面端新建或继续聊天，完成后按任务 ID 回传最终答复。服务端回复 `ack` 后，回传才算完成

首次监听自动生成安装 ID 和 Ed25519 密钥对。执行端默认待信任，管理员独立核对公钥指纹并授权，客户端保存配对记录、签名确认。只有收到验签成功回执后才收发业务数据。后续重连自动验签

**3.0 升级**　新协议 `agent-ws/2` 按服务端确认的授权范围隔离配对与任务。请先用旧版完成在途任务并确认回传，再同步升级两端、重新加载 MCP 和调度脚本，重新核对指纹配对。保留原安装 ID 和密钥。旧版队列和信任记录保留在原处，不自动继承。关闭清单上报也不能跳过认证。局域网及远程使用 `wss://`，明文 `ws://` 仅限本机回环联调。沿用旧设置时请检查[迁移说明](agent-works/dispatch/operations.md#身份持久化)

## 首次配对

1. 启动[本机模拟服务](agent-works/dispatch/testing.md#本地联调)或已实现[配对协议](agent-works/dispatch/protocol.md#配对与认证)的可信服务端，运行新版调度
2. 在客户端执行以下命令，或调用只读 MCP 工具 `public_fingerprint`。这两种查询都不会生成新身份

   ```sh
   cd ~/ai-mcp/agent-ws
   .venv/bin/python -B control.py fingerprint
   ```

3. 在服务端核对授权范围、Agent ID 和全部 16 组指纹，完全一致才点击「授权配对」。客户端自动保存并确认，无需填写 ID 或传递私钥
4. 查看 `health_check` 中的 `authentication`。显示 `authenticated` 时才可接收任务。默认自动上报本机项目路径、模型及推理等级，可[限制公开范围](agent-works/dispatch/operations.md#自动上报)

## 查看和控制调度

在 `~/ai-mcp/agent-ws` 执行下列命令。使用[控制脚本](control.py)管理本机监听者

| 目的 | 命令或操作 |
| --- | --- |
| 查看监听、心跳、队列和待恢复任务 | `.venv/bin/python -B control.py status` |
| 停止派发新任务 | `.venv/bin/python -B control.py stop`，等待在办任务结束和状态变为 `idle` |
| 解除停机标记 | `.venv/bin/python -B control.py enable`，随后手动运行调度或等待下次计划触发 |
| 立即启动或调整运行周期 | 在 Codex 桌面端打开计划任务「WebSocket 工作空间任务调度」 |
| 完全停用 | 停止监听并暂停桌面端计划任务 |

- `idle` 表示当前没有监听者，`stop requested: True` 表示已设置停机标记
- 暂停计划任务只阻止定时唤醒。调用 [`health_check`](.codex-mcp/websocket/server.py) 可查看当前状态，不启动监听
- 出现 `recovering` 或遗留占用时，先[核对原聊天](agent-works/dispatch/operations.md#恢复任务)

## 首次配置

1. 在本目录创建 Python 环境并[注册 MCP](register.py)。已有环境也要安装更新后的依赖。已注册且入口未变时跳过注册

   ```sh
   cd ~/ai-mcp/agent-ws
   python3.12 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   .venv/bin/python -B register.py
   ```

2. 在 Codex「设置 → MCP 服务器 → agent-ws → 环境变量」中配置 `WS_URL`。按需设置[连接认证](agent-works/dispatch/operations.md#连接与认证)与[队列并发](agent-works/dispatch/operations.md#队列与等待)
3. 重新加载 MCP。桌面端计划任务需在具备聊天工具的调度会话中加载 [dispatch.js](dispatch.js)。计划任务单独配置，定时唤醒可能消耗模型额度
4. 按[调度说明](#查看和控制调度)启动并完成[首次配对](#首次配对)。同一时间只有一个监听者。操作审批沿用各聊天的原生权限设置

修改环境变量后重启 MCP 并重新运行调度。注册脚本保留已有环境变量和工具超时
