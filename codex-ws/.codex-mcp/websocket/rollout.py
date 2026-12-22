"""读取本机已完成轮次的终稿，不经 MCP 传递长正文。"""
import asyncio
import json
import os
import re
from xml.sax.saxutils import escape
from pathlib import Path
from uuid import UUID


def _read(path, thread, turn, message):
    # BufferedReader 分块读，完整行再解码，避免拆开 UTF-8 字符。
    with path.open("rb", buffering=65536) as stream:
        meta = json.loads(stream.readline())
        if meta["type"] != "session_meta" or meta["payload"]["id"] != thread:
            return None
        active = False
        answer = None
        for line in stream:
            if not line.endswith(b"\n"):
                break  # 正在写入，下一次再读
            record = json.loads(line)
            p = record["payload"]
            kind = p.get("type")
            if record["type"] == "event_msg" and kind == "task_started":
                active = p.get("turn_id") == turn
                answer = None
            if not active or p.get("turn_id", turn) != turn:
                continue
            if record["type"] == "event_msg" and kind == "task_complete":
                if p.get("turn_id") != turn or answer is None:
                    return None
                last = p.get("last_agent_message")
                return answer if last is None or last == answer else None
            if record["type"] == "event_msg" and kind == "item_completed":
                item = p["item"]
                if item.get("type") != "AgentMessage" or p.get("turn_id") != turn:
                    continue
                text_type = "Text"
            elif (record["type"] == "response_item" and kind == "message"
                  and p.get("role") == "assistant" and p.get("status", "completed") == "completed"):
                item = p
                text_type = "output_text"
            else:
                continue
            if item.get("phase") != "final_answer" or (message and item.get("id") != message):
                continue
            # 两类事件可能记录同一条终稿，只合并单条消息内的文本段。
            parts = item["content"]
            if not parts or any(part["type"] != text_type for part in parts):
                return None
            answer = "".join(part["text"] for part in parts)
    return None


def _lookup(root, thread, turn, message):
    paths = list(root.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    if len(paths) != 1:
        return None
    path = paths[0]
    if path.resolve() != path or not path.is_file():
        return None
    return _read(path, thread, turn, message)


async def final_answer(thread, turn, message=None):
    if any(not isinstance(s, str) or str(UUID(s)) != s for s in (thread, turn)):
        raise ValueError("invalid session identifiers")
    root = (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions").resolve()
    # 桌面端可能先报告 completed，稍后才写完 task_complete。
    for delay in (0, .1, .25, .5, 1):
        if delay:
            await asyncio.sleep(delay)
        try:
            answer = await asyncio.to_thread(_lookup, root, thread, turn, message)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        if answer is not None:
            return answer
    return None


def _path(thread):
    if not isinstance(thread, str) or str(UUID(thread)) != thread:
        return None
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").resolve()
    paths = list((home/"sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    paths.extend((home/"archived_sessions").glob(f"rollout-*-{thread}.jsonl"))
    if len(paths) == 1 and paths[0].resolve() == paths[0] and paths[0].is_file():
        return paths[0]


def _delegated(item, plan, prompt):
    # 只核对桌面端结构化派发记录，不搜索聊天文本、工具正文或助手回复。
    method = "send_message_to_thread" if plan["resume"] else "create_thread"
    if item.get("namespace") != "codex_app" or item.get("name") != method:
        return False
    raw = item.get("output")
    if not isinstance(raw, str):
        return False
    source = re.fullmatch(r"<codex_delegation>\s*<source_thread_id>([^<]+)</source_thread_id>\s*"
                          r"<input>(.*)</input>\s*</codex_delegation>", raw, re.DOTALL)
    if not source or (plan.get("source") and source[1] != plan["source"]):
        return False
    return source[2] == prompt or source[2] == escape(prompt)


def _inspect(thread, plan, prompt):
    """只接受新聊天首轮或续聊基线的紧邻下一轮。后续人工追问不能替代原轮次。"""
    path = _path(thread)
    if not path:
        return None
    previous = plan.get("previous")
    before = None
    target = None
    matched = False
    with path.open("rb") as stream:
        meta = json.loads(stream.readline())
        if meta["type"] != "session_meta" or meta["payload"]["id"] != thread:
            return None
        for line in stream:
            if not line.endswith(b"\n"):
                break
            record = json.loads(line)
            data = record["payload"]
            kind = data.get("type")
            event = record["type"] == "event_msg"
            if event and kind == "task_started":
                if target:
                    break
                current = data["turn_id"]
                if before == previous:
                    if plan.get("turn") and plan["turn"] != current:
                        return None
                    target = current
                before = current
            if not target or data.get("turn_id", target) != target:
                continue
            if record["type"] == "response_item" and kind == "function_call_output":
                matched |= _delegated(data, plan, prompt)
            elif event and kind == "item_completed" and data.get("item", {}).get("type") == "FunctionCallOutput":
                matched |= _delegated(data["item"], plan, prompt)
            elif event and kind in ("task_complete", "turn_aborted") and matched:
                if kind == "turn_aborted":
                    return target, "interrupted", None
                return target, "completed", _read(path, thread, target, None)
    if matched:
        return target, "pending", None
    return None


async def inspect_dispatch(thread, plan, prompt):
    try:
        return await asyncio.to_thread(_inspect, thread, plan, prompt)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
