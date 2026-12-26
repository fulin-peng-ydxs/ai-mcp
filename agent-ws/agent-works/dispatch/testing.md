# 调度联调与测试

[调度入口](../../README.md) · [连接配置](operations.md#连接与认证)

在 `~/ai-mcp/agent-ws` 执行。未获真实任务派发授权时，只运行[自动化测试](#自动化测试)

## 本地联调

[模拟服务](../../examples/mock-server/server.py) 只监听本机，接受一个 MCP 客户端。调试记录最多保留 100 条，关闭服务后清空。**发送任务会创建真实聊天，可能消耗模型额度**

1. 确认调度连接本机测试地址。双击[启动模拟服务.command](../../examples/mock-server/启动模拟服务.command)，或执行 `.venv/bin/python -B examples/mock-server/server.py --open`
2. 在[调试页面](http://127.0.0.1:1897/)查看连接状态。未启动调度时手动运行一次，已在监听该地址时等待自动重连
3. 预览消息，发送后检查回复。页面自动确认结果，「继续聊天」复用会话 ID
4. 按 Ctrl+C 关闭模拟服务。监听者仍会重连，结束联调后按需停止监听

端口被占用时给启动命令加 `--port 1898`，同步修改 `WS_URL` 并重启监听。切换地址前先核对[队列范围](operations.md#队列与等待)

## 自动化测试

Python 测试使用临时队列和本机测试对端，Node.js 测试模拟桌面聊天。接管测试只暂停和终止自己创建的测试子进程

```sh
.venv/bin/python -B -m unittest discover -s .
node test_dispatch.js
```

接管测试默认缩短等待时间。验证完整超时时间可运行 `TEST_DEFAULT_TIMEOUT=1 .venv/bin/python -B -m unittest test_takeover.TakeoverTest.test_frozen_process`

## 真实续聊

仅在允许发送两条真实任务、端口 1897 空闲且调度指向本机测试地址时运行[续聊脚本](../../demo.py) `.venv/bin/python -B demo.py`。脚本沿用宿主默认模型和推理设置，核对两次回复的会话 ID，完成或等待 10 分钟后退出
