# WebSocket 消息协议

[调度入口](../../README.md) · [请求校验与队列](../../.codex-mcp/websocket/bridge.py) · [异常恢复](operations.md#恢复任务)

[配对认证](#配对与认证)成功后，服务端发送任务，`agent-ws` 接收并回传结果。每条 WebSocket 文本消息只放一个 JSON 对象。下面四行分别表示发送、受理、回传和确认

```jsonl
{"type":"task","id":"demo-01","prompt":"请回复你好"}
{"type":"accepted","id":"demo-01"}
{"type":"result","id":"demo-01","ok":true,"threadId":"00000000-0000-4000-8000-000000000123","output":"你好"}
{"type":"ack","id":"demo-01"}
```

## 配对与认证

客户端 [pairing.py](../../.codex-mcp/websocket/pairing.py) 与本机服务端 [trust.py](../../examples/mock-server/trust.py) 使用 `agent-ws/2`。首次连接与每次重连独立认证，不提供免认证或旧协议回退。认证帧为单个 JSON 文本对象，最多 2048 个字符

| 方向 | type | 字段与行为 |
|---|---|---|
| 客户端 → 服务端 | `hello` | `protocol` 为 `agent-ws/2`，`agentType` 为 `CODEX`，`agentId` 为安装 UUID v4，`publicKey` 为 Ed25519 原始 32 字节公钥的标准 Base64，`clientNonce` 为每次新生成的 32 字节随机数的小写十六进制 |
| 服务端 → 客户端 | `pending` | 未配对时仅发 type，等待管理员独立核对完整公钥指纹。模拟器最长等 10 分钟，过期断开，重连后重新申请 |
| 服务端 → 客户端 | `challenge` | `purpose` 初次批准为 `pair`，已绑定重连为 `auth`。`endpoint` 为双方约定的完整 WS_URL 的 UTF-8 字节取 SHA-256 后的小写十六进制。`scopeId` 为服务端确认的稳定授权范围标识，64 位小写十六进制。`nonce` 为一次性 32 字节随机数的小写十六进制 |
| 客户端 → 服务端 | `proof` | 原样带回 `nonce`，`signature` 为 64 字节 Ed25519 签名的标准 Base64。首次必须先原子保存绑定，后续必须匹配本地记录 |
| 服务端 → 客户端 | `authenticated` | 验签成功并持久化绑定后，返回 type、本次 `nonce` 和相同的 `scopeId`。客户端校验成功后才启动业务收发 |
| 服务端 → 客户端 | `denied` | `reason` 可为 `rejected`、`revoked`、`busy`、`expired`、`invalid_proof`、`scope_mismatch`、`identity_conflict` 等。关闭连接，重试仍须完整认证 |

服务端从已验证的租户、账号和授权边界确定 `scopeId`。同一授权范围刷新令牌时保持不变，切换范围时必须不同。不要使用原始令牌、客户端自行声明的租户或 Agent ID 充当授权依据。将此标识纳入挑战、签名、回执、配对和任务归属，缺失或不一致时拒绝业务收发。旧版 `agent-ws/1` 无法提供该字段，双方需同步升级

公钥指纹使用原始公钥的 SHA-256，大写十六进制每 4 位一组，共 16 组。服务端自行计算。签名内容是下列字段值依次组成的 JSON 字符串数组，无空格或换行，UTF-8 编码。Base64 使用标准字母表和末尾填充，不转义正斜杠

```text
[protocol,purpose,endpoint,scopeId,agentType,agentId,publicKey,clientNonce,nonce]
```

1. `wss://` 校验证书和主机名。反向代理后的服务端按对外公开的完整地址计算摘要。默认的本机 `ws://127.0.0.1:1897/ws` 仅用于同用户联调。模拟服务发出挑战前在共享的私有 `state/local-<clientNonce>.json` 原子写入同一挑战，客户端核对并删除。明文传输不提供 TLS 的保密性
2. 挑战仅供生成它的当前连接使用。模拟服务等待签名最多 30 秒，验签失败、超时、取消或断开即失效。客户端等待挑战或成功回执分别最多 30 秒，收到 `pending` 时单独等待人工审核，客户端最多等 605 秒。审批绑定当前申请版本，重复、过期或其他连接的批准无效
3. 首次核对通过后只认可该安装 ID 对应的公钥。重连跳过人工核对，重新签名。服务端保存成功但回执丢失时下次按已绑定身份重新认证。保存信任记录时同步更新审批版本，之前可以取消，之后只能撤销信任。未完成配对时重新核对。拒绝或撤销后管理员须明确允许重新申请
4. 鉴权依据为已验签的连接。清单必须匹配该连接的 Agent ID 和类型。结果必须属于该执行端的任务。服务端控制项目授权与任务归属，客户端不能通过消息指定其他身份。认证失败禁止派发、上报、结果补发和 ACK

## 执行端清单

[自动上报](operations.md#自动上报)默认开启。每次认证后的第一条客户端业务帧为 `register`。定期采集，内容变化时补发完整快照。重连发送最近一次快照。以下为节选

```json
{"type":"register","agentId":"7e1ae3b4-fb34-42dd-8356-41df5e2e7453","agentType":"CODEX","maxConcurrency":3,"workspaces":[{"path":"/dev/data","projectKey":"git.example.org/team/data"},{"path":"/dev/admin"}],"capabilities":[{"model":"gpt-6.3-astra","levels":["low","medium","high","xhigh","max","ultra"]}]}
```

- [调度脚本](../../dispatch.js) 从 `list_projects` 提取本地主路径。MCP 排除重复、缺失、不可访问或不在配置范围内的目录，不展开附加根目录，不读取 Git 远程地址
- [采集程序](../../.codex-mcp/websocket/inventory.py) 用本机 `codex app-server` 的 [model/list](https://learn.chatgpt.com/docs/app-server#list-models-modellist) 分页读取可见模型，按模型保留任务协议与桌面新建、续聊接口共同允许的等级。未发起推理，目录不保证账号额度或实际调用成功
- `agentId` 仅使用[客户端生成并保存的 UUID](operations.md#身份持久化)。ID 只标识实例，不能代替凭据。仅向通过上述认证的连接发送清单
- 服务端按当前连接完整替换清单，收到空数组时清除对应记录。清单没有任务 ID，无需回包或 `ack`，不进入任务队列。断线时暂停新派发
- 采集失败时携带 `errors` 数组。`projects_unavailable` 或 `models_unavailable` 清空相应部分，另一部分仍可展示。启动 60 秒仍无快照，或上次采集后超过配置间隔加 60 秒未刷新时，`inventory_stale` 清空两部分。出现错误应暂停新派发，恢复后再按新清单核实。原有结果回传继续工作
- 任务的 `workspace`、`model` 和 `thinking` 分别对应所选路径、模型 ID 和该模型的一个等级。服务端在同一执行端上匹配全部条件，清单本身不授予执行权限

## 任务字段

| 字段 | 要求 |
| --- | --- |
| `type` | 必填，取值 `task` |
| `id` | 必填，匹配 `[A-Za-z0-9_.:-]{1,96}`。每个新任务使用唯一 ID，重发时保持原值 |
| `prompt` | 必填，非空文本，最多 65536 个 UTF-8 字节。队列以明文存储，勿传凭据 |
| `threadId` | 可选，上次结果中的会话 UUID，兼容 `sessionId` |
| `workspace` | 可选，已加入本机 Codex 的项目根目录绝对路径 |
| `model`、`thinking` | 可选，使用本机可用模型和推理等级。`thinking` 兼容 `reasoningEffort` |
| `approvalMode` | 省略或填 `inherit`。尝试指定其他审批模式会返回 `unsupported_approval_mode`，任务不入队 |

续聊沿用 `threadId`，另分配任务 ID

```json
{"type":"task","id":"demo-02","threadId":"00000000-0000-4000-8000-000000000123","prompt":"继续上一条"}
```

## 路由与并发

- 有会话 ID 时按实际工作目录调度。另传的 `workspace` 不一致时返回 `workspace_mismatch`。只有确认会话不存在才改为新建
- 新建时按 `workspace` 唯一匹配本地项目，匹配失败返回 `workspace_unavailable`。无项目的新聊天共用一个串行队列
- 同一工作空间的任务按入队顺序执行，上一个结果写入回传队列后即可执行下一个，无需等待 `ack`。不同空间可乱序完成，按 `id` 关联结果

## 确认与重试

| 收到的消息 | 服务端处理 |
| --- | --- |
| 未收到 `accepted` 或 `result`，且无明确拒绝 | 正式编排服务保存原请求，确认可安全重投时按相同 ID 和内容重发。[本机模拟器](testing.md#本地联调)仅供人工核对。相同 ID 不同内容返回 `id_conflict` |
| `accepted` | 任务已入队，仍需等待业务结果。此时尚不能认定操作获批 |
| `error` | 检查 `error` 字段。`invalid_request` 需要修正请求，`queue_full` 需要先处理积压 |
| `result` | 按 ID 去重并保存结果，成功和失败都要回复 `ack`。重复结果也要再次确认 |

服务端先持久化任务归属再派发，按授权范围、执行端绑定和任务 ID 核对结果。结果提交后才发送 `ack`。相同结果重复到达只补发确认，归属不符、未知任务或内容冲突时不确认。断线重连后会补发未确认的结果。确认记录超过[保留期](operations.md#队列与等待)后，同一 ID 可能再次执行

成功时 `output` 是本轮最终正文，长回复也只发一条消息。接收端需容纳整条 JSON。无法确认完整性时返回 `final_unavailable_or_truncated`

失败时 `ok=false`，原因见 `error`。`thread_busy`、`needs_attention` 或 `approval_denied` 应先检查原聊天。等待超时不代表原操作已取消，禁止自动重派状态不明的任务
