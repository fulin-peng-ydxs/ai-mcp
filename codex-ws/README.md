# Codex WebSocket 调度

桌面端本地 Cron 每 5 小时检查一次，在触发小时的第 43 分钟运行。首次取得文件锁的调度会话长期运行，后续重复调度退出。锁已释放时，下次调度接管。需要提前恢复可在计划任务「WebSocket 工作空间任务调度」选择立即运行。定时唤醒可能消耗模型额度，宿主休眠、退出或调度延迟会影响恢复时间。

## 各组件负责什么

```mermaid
flowchart LR
  C[桌面端每 5 小时 Cron] --> D[调度会话 dispatch.js]
  D <-->|stdio 工具调用| M[本机 codex-ws MCP]
  M <-->|WebSocket| S[你的服务端]
  M <--> Q[(SQLite 收件和回传队列)]
  D <-->|桌面工具| W[新建聊天或续聊 threadId]
```

1. WebSocket 服务端负责接受连接、发任务和确认结果。MCP 主动连接它。服务端尚未收到 accepted 的请求要自行保存和重发。
2. 调度会话在 [dispatch.js](dispatch.js) 里阻塞等下一条任务。新实例发现健康监听时退出，发现失联且仍持锁的旧进程时执行[强制接管检查](.codex-mcp/websocket/takeover.py)。
3. [MCP 工具](.codex-mcp/websocket/server.py) 经 [WebSocket 客户端](.codex-mcp/websocket/bridge.py) 收消息。SQLite 保存已接收但尚未处理或确认的请求。
4. 调度会话选定聊天，等待对应轮次完成，再调用 finish 将本轮最终答复交给 MCP。收到 ack 才算回传完成。

| 想改的内容 | 维护位置 |
| --- | --- |
| 触发周期、调度模型 | 桌面端计划任务「WebSocket 工作空间任务调度」 |
| 连接 URL、标识、阻塞时长、最大并发数 | Codex 设置 → MCP 服务器 → codex-ws → 环境变量 |
| 单次请求的编号、正文、目标聊天、模型和推理等级 | WebSocket task 消息 |
| MCP 启动入口和工具超时 | Codex 用户级 MCP 注册。工具超时为 87000 秒 |
| 调度和工作会话的原生审批模式 | 桌面端每个聊天输入区下方的权限菜单 |

## 权限边界

当前桌面端自动化、创建聊天和续聊接口不提供原生权限模式参数。缺省或 approvalMode 为 inherit 时沿用宿主设置。显式指定 auto、manual、full 等其他模式时，MCP 返回 unsupported_approval_mode，不入队。已收到 accepted 只代表队列受理，不表示 Codex 批准业务操作。权限拒绝时请核实对应聊天，避免重复派发。

## 在 Codex 中配置

打开 **设置 → MCP 服务器 → codex-ws → 环境变量**。值均按字符串填写。保存后重启该 MCP，再运行调度。运行中的进程不会自动接收修改。无需修改调度提示词或维护项目 TOML 文件。

| 环境变量 | 内置默认值 | 作用 |
| --- | --- | --- |
| `WS_URL` | `ws://127.0.0.1:1897/ws` | 目标服务地址，允许 ws 和 wss |
| `WS_HEADERS` | `{}` | 握手请求头，填单行 JSON 对象，重连也会携带 |
| `WS_LOOPBACK_ONLY` | `false` | true 仅接受回环 IP 字面量，false 允许本机、局域网和远程 IP 或域名 |
| `WS_OPEN_SECONDS` | `8` | 连接超时，1–600 秒 |
| `WS_PING_SECONDS` | `20` | WebSocket 网络 ping 间隔，1–600 秒 |
| `WS_RETRY_SECONDS` | `30` | 断线后指数退避的最大间隔，1–600 秒 |
| `WS_RESULT_RETRY_SECONDS` | `30` | 未确认结果重发间隔，1–600 秒 |
| `WS_HEARTBEAT_SECONDS` | `60` | 调度脚本确认存活的间隔，1–600 秒 |
| `WS_HEARTBEAT_TIMEOUT_SECONDS` | `240` | 调度失联超时，至少为心跳间隔的 3 倍，最多 3600 秒 |
| `WS_RECOVERY_TIMEOUT_SECONDS` | `600` | 进入恢复后允许自动解除未知占用前的等待时间，1–86400 秒，仅在下一项开启时生效 |
| `WS_AUTO_RELEASE_UNKNOWN` | `false` | 仅当未记录聊天 ID 且查完本地普通及归档历史均无匹配标题时，允许超时解除。改名或历史同步延迟可能导致同目录任务并行 |
| `WS_WAIT_SECONDS` | `86400` | 累计空闲等待时间，1–86400 秒 |
| `WS_ON_TIMEOUT` | `renew` | renew 继续等待，exit 结束本次调度 |
| `WS_MAX_PENDING` | `500` | 未确认任务和结果合计上限，1–10000 |
| `WS_MAX_CONCURRENCY` | `3` | 同时执行的工作空间数，整数 1–64。设为 1 恢复全局串行 |
| `WS_RETENTION_DAYS` | `7` | 已确认记录保留天数，1–365 |
| `WS_TOKEN_ENV` | 留空 | 可选，填承载 Bearer 令牌的环境变量名，该变量也须传入 MCP |

省略某一项会采用其默认值。若要恢复默认设置，请删除该项。除 WS_TOKEN_ENV 外，请勿保留空值。错误配置会触发校验失败。

例如，分别填写下面的地址和请求头，不要给整段 JSON 再加一层引号。

```text
WS_URL=wss://tasks.example.com/ws
WS_HEADERS={"X-Client-Id":"codex-mac-01","Tenant-Id":"team-01"}
```

- 请求头最多 16 个，名称大小写不可重复，值为 1–4096 个可打印 ASCII 字符。客户端负责 Host、Connection、Upgrade、Sec-WebSocket-* 等协议头。URL 不接受用户信息或片段。禁用代理和重定向。
- 只连接可信对端，远程推荐 wss。可在 WS_HEADERS 设置 Authorization，或通过 WS_TOKEN_ENV 指定令牌来源，二者择一。直接填写的凭据会以明文保存在 Codex 用户配置中。不要将令牌写入 URL、提示词或项目文件。
- MCP 服务只读取进程环境。终端的 control.py 会从 Codex 用户注册中查询 WS_URL 来定位队列。项目的 .mcp.json 只声明启动命令。如需注册，请用 `python3 register.py`，该脚本保留已有注册。不要用通用同步脚本把项目声明覆盖到 Codex，避免清空用户环境变量。
- 按完整 URL 字符串隔离队列和消息 ID。协议、主机、端口、路径或查询参数变化都会切换队列，切回原 URL 后继续处理原队列。仅修改请求头会沿用队列，切换账号前先确认原队列已处理完毕。保留 state/legacy-url.sha256 以便原地址继续使用升级前的 queue.sqlite。

## 消息格式

每条 WebSocket 文本帧承载一个 JSON 对象。必填 type、id、prompt。id 使用 1 到 96 个 ASCII 字母数字、点、下划线、冒号或连字符，跨重连保持唯一。prompt 原样传递，最多 65536 个 UTF-8 字节。model 和 thinking 可省略，受本机可用模型和推理档位约束。thinking 也可写作 reasoningEffort。不会把消息拼入脚本或命令。

```json
{"type":"task","id":"demo-01","prompt":"请回复你好","model":"gpt-6.3-astra","thinking":"low"}
```

入队后返回 accepted。接收端如果未收到 accepted 或 result，应按原 ID 重发原请求。重复 ID 内容不同会返回 id_conflict。每轮最终只返回对应会话的最终文本，接收端按 id 去重并发送 ack。以下 UUID 为示意。

```json
{"type":"accepted","id":"demo-01"}
{"type":"result","id":"demo-01","ok":true,"threadId":"00000000-0000-4000-8000-000000000123","output":"你好"}
{"type":"ack","id":"demo-01"}
```

续聊传 threadId 或 sessionId，取值为上次返回的桌面端会话 UUID。确认查无此会话才新开，未提供时默认新开无项目聊天。自动审批拒绝时返回 approval_denied，不能自动重试。忙碌或权限错误时返回错误，防止误投。举例

```json
{"type":"task","id":"demo-02","threadId":"00000000-0000-4000-8000-000000000123","prompt":"继续上一条"}
{"type":"result","id":"demo-02","threadId":"00000000-0000-4000-8000-000000000123","ok":false,"error":"thread_busy"}
{"type":"ack","id":"demo-02"}
```

### 工作空间与并发

新任务可用 `workspace` 指定已添加到本机 Codex 的项目主目录绝对路径。例如

```json
{"type":"task","id":"a1","workspace":"/Users/me/projects/A","prompt":"检查构建结果"}
{"type":"task","id":"a2","workspace":"/Users/me/projects/A","prompt":"运行单元测试"}
{"type":"task","id":"b1","workspace":"/Users/me/projects/B","prompt":"查看测试报告"}
```

并发上限至少为 2 时，a1 和 b1 可同时执行，a2 等 a1 的结果入回传队列后再执行，无需等 ack。跨工作空间按完成情况回传，请用 id 关联。相同工作空间即使会话不同也按入队顺序执行。上限只约束本调度器派发的任务。

- 续聊按桌面会话的实际工作目录分组，只需传 threadId。另传 workspace 必须与会话目录相符，否则返回 `workspace_mismatch`。
- 未提供 threadId 或确认查无会话时，按 workspace 新建本地项目聊天。找不到唯一匹配的本地项目时返回 `workspace_unavailable`。未指定 workspace 的新聊天共用一个串行队列。
- 等待工作空间的任务保留在 SQLite 的 queued 状态，重启后继续调度。已派发的新版任务进入自动找回流程。超时或需要人工介入时，请先核查原聊天，避免重复执行。

### 长回复

调度器等到本轮 completed 后才取最终回复。桌面预览可能截断正文、去掉标题和换行。MCP 按已关联的会话和轮次，从本机 `$CODEX_HOME/sessions`（默认 `~/.codex/sessions`）分块读取记录，拼接同一条终稿的文本段，并核对本轮完成事件。读取失败时再尝试桌面接口 read_thread。无法确认完整性时返回 `final_unavailable_or_truncated`，可凭 threadId 查看原聊天。

回复没有 20,000 字符上限。服务端仍接收一条 `result`，完整正文放在 `output`，按原协议回复 ack。接收端的单条 WebSocket 消息大小限制需能容纳整个 JSON。升级后请重启 codex-ws 并重新运行调度，以加载新版 finish 工具。

SQLite 明文存放在本机私有 state 目录。默认未确认的任务和结果合计上限 500，满时返回 queue_full。断线自动退避重连，未确认结果重连即补发，在线每 30 秒重发，确认后保留 7 天用于去重。过期后同 ID 可再次执行。请勿在提示词中传递凭据。

## 等待和停止

调度脚本用唯一 owner 启动监听。空闲时每次阻塞最多一个心跳间隔，消息到达会立即唤醒。收到 heartbeat 时脚本马上重新进入等待，以此确认调度存活。等待业务会话期间由脚本定时发送心跳。两种方式都在同一段 JavaScript 内运行，无需模型逐次推理。每次心跳保留空闲计时，累计到 WS_WAIT_SECONDS 时才按 WS_ON_TIMEOUT 续期或退出。默认 24 小时续期，未做全天压测。业务会话另有 24 小时等待上限，超时不主动取消业务操作。

| 场景 | 处理 |
| --- | --- |
| 服务端断开 | MCP 持续重连。网络状态与调度心跳相互独立 |
| 正常取消阻塞调用、收到 release 或 stdio 关闭 | 关闭连接并释放监听锁 |
| 调度脚本消失且未通知 MCP | 自最后一次确认起默认 240 秒后，MCP 关闭连接、释放锁，旧 owner 不得继续派发或回写 |
| MCP 进程退出 | 操作系统释放锁。下一次定时或手动运行接管 |
| 心跳过期但旧 MCP 卡住，仍持锁 | 下一次独立调度启动时检查身份，符合条件才终止旧进程并接管 |
| 手动 stop | 保存停机标记，后续定时检查不会重新启动。enable 解除标记 |

### 第四层恢复与强制接管

新调度调用 `heartbeat(start=true)` 时，先尝试正常取锁。若未能取锁，且距上次调度心跳超过 `WS_HEARTBEAT_TIMEOUT_SECONDS + 10` 秒（默认 250 秒），才进入以下流程。仅断网、队列空闲或一条任务执行时间长，均不会直接触发终止。

监听者在打开 SQLite 前就发布身份和启动时间。若初始化时卡住，仍处于 connecting 且尚无首次心跳，按本次取得监听锁的时间计算同样的超时。系统时间与单调时钟都需超过阈值。

1. 用 `takeover.lock` 确保同一时间只有一个接管者。核对系统进程锁 `listener.owner` 的持有者、监听标识、UID、启动时间、启动命令及主锁文件。等待 1 秒后复核。
2. 确认仍超时且持锁，先发送 SIGTERM。等待 3 秒仍未释放时，再次核验后才发送 SIGKILL。仅针对本目录对应的旧 MCP 进程。不会删除锁文件、终止 Codex 桌面端或取消业务会话。
3. 只有取得原 `listener.lock` 的独占锁后才能恢复队列并建立连接。已排队的任务继续执行，未确认的结果重新发送。派发中的任务按下述规则恢复。

250 秒是允许接管的门槛。接管依赖新的独立 MCP 进程启动，可能还要等一个调度周期。若身份无法验证、操作系统不允许检查或终止、强制终止后仍无法取锁，则报告异常。人工停机标记生效期间不启动接管。可通过 `control.py status` 查看本次接管信号和时间。

若原监听仍超时且接管者持有接管锁超过 30 秒，下一次独立调度会核验 `takeover.owner` 与接管者身份，按同样的两阶段退出流程回收接管锁，再核验原监听。30 秒覆盖正常核验和等待退出时间。缺少可信身份时不发送信号。

### 自动找回聊天与回传

WebSocket 消息格式保持不变，服务端仍用原任务 id 关联结果并回复 ack。调度器生成内部唯一标识 `WS-<32 位随机十六进制串>`，新建聊天使用该标识作为标题。原始消息保持不变，续聊不会改名。建议结果回传前保留新聊天的标题。

| 异常位置 | 新调度的处理方式 |
|---|---|
| 已领取，尚未写入派发意图 | 恢复到原排队位置，此时桌面调用尚未发生 |
| 已准备发出新聊天请求，聊天 ID 尚未写回 | 分页查询本机普通和归档历史，按完整标题唯一匹配，复核创建时间和指定目录 |
| 续聊发送后未写回 | 派发前已保存目标会话和上一轮 ID，只核对紧邻的下一轮 |
| 已关联会话或已找回 | 用已保存的会话和轮次继续核查，后续追问不会替代原结果 |
| 结果已入回传队列 | 等待服务端 ack，未确认时重发结果，不重发任务 |

派发后状态不明时，任务进入 `recovering`，保留工作空间占用和并发名额。调度器定期复查，默认约每 5 秒一次。未找到标题时退避至最多每分钟一次。核对本地派发记录的调用类型、原始消息及可用的调度来源 ID 后，绑定目标轮次。收到本轮完成记录后提取完整终稿，沿用原任务 id 回传。找回过程中再次重启仍会继续核查。

查询出错、重名、原始消息不符、缺失本机记录或无法核实终稿时，保留占用并继续复查。默认不因等待超时重发原任务或解除占用。主动开启 `WS_AUTO_RELEASE_UNKNOWN` 后，仅对超时且完整查询无匹配的新聊天返回 `dispatch_unknown_check_before_retry` 并解除占用。该选项不能证明原任务未执行。可用 `control.py status` 查看找回中的任务 ID 及聊天 ID 或标题。

只有确认原业务已经结束后才可手动解除。先执行 `python3 control.py stop`，待 status 显示 idle 后运行 `python3 control.py resolve --confirmed-idle 任务ID`，再执行 `python3 control.py enable` 并重新运行调度。手动解除将结束该任务的自动找回，并为尚未回传的恢复任务生成 `manually_resolved_check_before_retry`，不会重新执行原任务。

**升级到 1.4** 时，请在空闲时停止旧调度、重新加载 codex-ws 后再启动调度。首次获得监听权时自动补充缺少的 workspace、dispatch 列。旧任务没有派发标识，沿用原来的 `interrupted_check_before_retry` 处理方式，已知聊天结束后解除占用，未知聊天仍需人工核实。1.1 缺少监听身份，1.2 缺少首次心跳前的启动记录和接管锁身份，缺少相应记录时无法强制回收。

在本目录运行

```sh
python3 control.py status
python3 control.py stop
python3 control.py enable
```

stop 设置持久停机标记，空闲时约 5 秒内退出，处理中的任务先完成，未确认结果保留。enable 解除标记，在下次调度或手动立即运行时启动。要完全停用还需暂停桌面端计划。status 以锁和队列为准，时间字段为 Unix 秒。

## 本地模拟服务

[模拟服务](examples/mock-server/server.py)和[调试页面](examples/mock-server/index.html)用于手动发送任务、查看回复和通信日志。服务仅监听本机，允许一个 MCP 客户端连接，最多在内存中保留 100 条任务记录。关闭服务后记录清空

首次使用时，在 `codex-ws` 目录下准备 Python 环境。已有可用的 `.venv` 可跳过这一步

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

1. 在 macOS 双击[启动模拟服务.command](examples/mock-server/启动模拟服务.command)，或在 `codex-ws` 下运行 `.venv/bin/python -B examples/mock-server/server.py --open`，浏览器会打开[本地页面](http://127.0.0.1:1897/)
2. 确认 MCP 的 `WS_URL` 指向 `ws://127.0.0.1:1897/ws`，运行「WebSocket 工作空间任务调度」。如果调度已经在等待此地址，等它自动重连即可
3. 连接后可先预览 JSON。点击「发送任务」会触发真实聊天并可能消耗模型额度。收到回复后，模拟服务自动发送 ACK，点击「继续聊天」可复用会话 ID
4. 在启动服务的终端按 Ctrl+C 停止模拟服务。仍在运行的 MCP 会继续尝试重连

如果 1897 已被占用，可在 `codex-ws` 下运行 `./examples/mock-server/启动模拟服务.command --port 1898 --open`。按[配置说明](#在-codex-中配置)同步调整 `WS_URL` 的端口并重启 MCP 和调度。只传 `--port 1898` 可关闭自动打开浏览器的行为

## 验证

```sh
.venv/bin/python -B -m unittest -v test_env test_bridge test_endpoint test_stdio test_rollout test_parallel test_heartbeat test_takeover test_recovery
node test_dispatch.js
```

强制接管测试仅使用临时目录和本机随机端口，通过 SIGSTOP 冻结测试启动的子进程。默认缩短心跳超时至 3 秒，保留 10 秒缓冲。使用 `TEST_DEFAULT_TIMEOUT=1 .venv/bin/python -B -m unittest -v test_takeover.TakeoverTest.test_frozen_process` 可实测默认 250 秒门槛。

如需自动测试续聊，先停止占用 1897 的模拟服务，确认允许创建测试聊天后运行 [`.venv/bin/python demo.py`](demo.py)。调度器连接后，脚本会自动发送两条回环测试，确认返回相同的会话 ID。该测试会消耗少量模型额度。测试对端在完成或 10 分钟后退出

实现入口为 [调度脚本](dispatch.js)、[MCP 服务](.codex-mcp/websocket/server.py) 及 [WebSocket 与持久化队列](.codex-mcp/websocket/bridge.py)。调度脚本由桌面端 functions.exec 加载，依赖当前版本桌面工具接口。更换版本后应再次验证。依赖隔离在 .venv 中。
