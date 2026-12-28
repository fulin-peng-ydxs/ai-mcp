# 调度联调与测试

[调度入口](../../README.md) · [连接配置](operations.md#连接与认证)

在 `~/ai-mcp/agent-ws` 执行。未获真实任务派发授权时，只运行[自动化测试](#自动化测试)

## 本地联调

[模拟服务](../../examples/mock-server/server.py) 只监听本机，接受一个 MCP 客户端。配对和拒绝记录按地址保存在 `state/mock-<地址摘要>.json`，服务重启后仍生效。任务调试记录仅在内存保留最近 100 条，服务重启后不再确认丢失记录的结果。管理页面默认信任本机操作人，仅用于受控单用户环境，禁止对外转发。**发送任务会创建真实聊天，可能消耗模型额度**

1. 确认调度连接本机测试地址。双击[start.command](../../examples/mock-server/start.command)，或执行 `.venv/bin/python -B examples/mock-server/server.py --open`
2. 在[调试页面](http://127.0.0.1:1897/)查看连接状态。未启动调度时手动运行一次，已在监听该地址时等待自动重连
3. 在客户端运行 `.venv/bin/python -B control.py fingerprint`，核对页面显示的 ID 和完整指纹后勾选确认，点击「授权配对」。未授权时发送按钮不可用，清单不可见。拒绝或撤销后，选择「允许重新申请」并重新核对才可恢复
4. [自动上报](operations.md#自动上报)默认开启。点击「上报清单」核对 `agentId` 和当前连接的完整快照。工作空间和模型提供候选项，选中模型后检查可选等级。查看清单无需发送任务
5. 预览消息，发送后检查回复。页面自动确认结果，「继续聊天」复用会话 ID
6. 按 Ctrl+C 关闭模拟服务。监听者仍会重连，结束联调后按需停止监听

端口被占用时给启动命令加 `--port 1898`，同步修改 `WS_URL` 并重启监听。切换地址前先核对[队列范围](operations.md#队列与等待)

## 自动化测试

Python 测试使用临时队列和本机测试对端，[清单测试](../../test_inventory.py) 用临时程序模拟 App Server 的分页响应、超时和错误，Node.js 测试模拟桌面聊天。[配对测试](../../test_pairing.py)覆盖拒绝、重连、签名重放、冒用、私钥缺失和撤销。进程级测试使用系统钥匙串，按临时安装 ID 创建凭据并在结束后清理。接管测试只暂停和终止自己创建的测试子进程

```sh
.venv/bin/python -B -m unittest discover -s .
node test_dispatch.js
```

默认上报、ID 文件权限、拒绝手动覆盖、禁用上报、损坏文件保护由清单测试覆盖。冻结进程测试核对接管前后的注册帧与 UUID，并验证原队列继续回传。接管测试默认缩短等待时间。验证完整超时时间可运行 `TEST_DEFAULT_TIMEOUT=1 .venv/bin/python -B -m unittest test_takeover.TakeoverTest.test_frozen_process`

## 真实续聊

仅在允许发送两条真实任务、端口 1897 空闲且调度指向本机测试地址时运行[续聊脚本](../../demo.py) `.venv/bin/python -B demo.py`。脚本复用同地址模拟服务的信任记录。初次使用需在终端核对指纹并输入 `YES`。脚本沿用宿主默认模型和推理设置，核对两次回复的会话 ID，完成或等待 10 分钟后退出
