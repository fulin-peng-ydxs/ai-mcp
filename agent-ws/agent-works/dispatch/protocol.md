# WebSocket 消息协议

[调度入口](../../README.md) · [请求校验与队列](../../.codex-mcp/websocket/bridge.py) · [异常恢复](operations.md#恢复任务)

服务端发送任务，`agent-ws` 接收并回传结果。每条 WebSocket 文本消息只放一个 JSON 对象。下面四行分别表示发送、受理、回传和确认

```jsonl
{"type":"task","id":"demo-01","prompt":"请回复你好"}
{"type":"accepted","id":"demo-01"}
{"type":"result","id":"demo-01","ok":true,"threadId":"00000000-0000-4000-8000-000000000123","output":"你好"}
{"type":"ack","id":"demo-01"}
```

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
| 未收到 `accepted` 或 `result`，且无明确拒绝 | 保存原请求，重连后按相同 ID 和内容重发。相同 ID 不同内容返回 `id_conflict` |
| `accepted` | 任务已入队，仍需等待业务结果。此时尚不能认定操作获批 |
| `error` | 检查 `error` 字段。`invalid_request` 需要修正请求，`queue_full` 需要先处理积压 |
| `result` | 按 ID 去重并保存结果，成功和失败都要回复 `ack`。重复结果也要再次确认 |

断线重连后会补发未确认的结果。确认记录超过[保留期](operations.md#队列与等待)后，同一 ID 可能再次执行

成功时 `output` 是本轮最终正文，长回复也只发一条消息。接收端需容纳整条 JSON。无法确认完整性时返回 `final_unavailable_or_truncated`

失败时 `ok=false`，原因见 `error`。`thread_busy`、`needs_attention` 或 `approval_denied` 应先检查原聊天。等待超时不代表原操作已取消，禁止自动重派状态不明的任务
