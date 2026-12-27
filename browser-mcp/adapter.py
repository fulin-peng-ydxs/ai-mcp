"""One account-bound adapter. The same browser bridge serves every adapter."""
import importlib
import json
from functools import cached_property
from pathlib import Path
import re
import socket

from native import MAX_REQUEST, SOCKET, frame, receive

ROOT = Path(__file__).resolve().parent
CATALOG = json.loads((ROOT / "catalog.json").read_text())

ERRORS = {
    "unknown_adapter": "当前扩展中没有该适配器，请检查构建结果并重载扩展。",
    "adapter_mismatch": "扩展响应与目标系统不匹配，已拦截。",
    "bridge_offline": "请打开 Chrome 并加载浏览器助手，必要时点击扩展图标重连。",
    "login_required": "请在安装扩展的 Chrome 中登录目标站点。",
    "invalid_section": "章节标识缺失、重复、层级不符，或两份正文结构不一致，请读取 rich 核对。",
    "has_children": "存在子节点或尚未确认为空。请核对下级内容，整章替换或删除须明确包含子章节。",
    "invalid_parent": "请使用当前知识库的目录节点 UUID。",
    "invalid_recycle": "无法在回收站中核对该文档的身份与归属，已停止恢复。",
    "operation_unconfirmed": "未能确认管理操作结果，请先检查书架、目录、文档或回收站，不要自动重试。",
    "bad_request": "请按工具参数定义调用。",
    "account_changed": "站点账号与本机绑定不一致，已停止操作。",
    "out_of_scope": "查询范围或数据标识不匹配，已拦截结果。",
    "forbidden": "当前账号无权执行此操作。",
    "not_found": "未找到目标。",
    "timeout": "请求超时，请稍后再试。",
    "network_error": "无法连接站点，请检查网络和扩展站点权限。",
    "rate_limited": "站点限流，请稍后再试。",
    "unsupported_format": "暂不支持此正文格式。",
    "too_large": "输入或站点响应超出大小限制。",
    "invalid_image": "请使用有效的 PNG 或 JPEG 图片，文件名须指向 state/images/ 下的普通文件。",
    "paragraph_required": "替换为富文本时，原文必须是唯一、完整的独立普通段落。",
    "upload_unavailable": "未能启动图片上传，请检查 Chrome 普通窗口、扩展版本和标签组权限。",
    "upload_address": "站点已接收图片，但未返回可用的语雀图片地址。请核对附件，不自动重试。",
    "upload_rejected": "语雀拒绝了上传请求。请核对文件与附件，正文尚未提交。",
    "upload_unconfirmed": "图片可能已上传，未提交正文。请先核对文档和附件，不要自动重试。",
    "write_disabled": "当前工具未获写入权限，请检查本机 write_tools 设置和扩展版本。",
    "preview_expired": "预览已失效、参数不符或已使用，请重新预览。",
    "version_conflict": "目标状态与预览不一致，请核对最新内容。",
    "ambiguous_text": "原文不唯一，请补充上下文。",
    "text_not_found": "未匹配到可编辑的原文。",
    "no_change": "目标内容已存在或与原文相同。",
    "csrf_unavailable": "未取得站点防伪校验值，请检查扩展权限及登录状态。",
    "private_book_required": "该操作仅支持本人拥有的私密知识库。",
    "draft_conflict": "存在未同步的草稿，请先核对草稿和已发布版本。",
    "duplicate_title": "已有同名对象，请先核对目标和位置。",
    "create_unconfirmed": "创建或后续保存未确认，请先核对文档列表、目录和正文，勿自动重试。",
    "update_unconfirmed": "保存结果未确认，请检查草稿和已保存正文，不要自动重试。",
    "invalid_response": "返回数据异常，请核对站点接口版本。",
}


def matches(spec, value):
    if "oneOf" in spec:
        return sum(matches(option, value) for option in spec["oneOf"]) == 1
    if "enum" in spec:
        return value in spec["enum"]
    kind = spec["type"]
    if kind == "object":
        props = spec["properties"]
        return (isinstance(value, dict) and not value.keys() - props.keys()
                and not set(spec["required"]) - value.keys()
                and all(matches(props[k], v) for k, v in value.items()))
    if kind == "array":
        return (isinstance(value, list) and spec["minItems"] <= len(value) <= spec["maxItems"]
                and all(matches(spec["items"], v) for v in value))
    if kind == "integer":
        return type(value) is int and spec["minimum"] <= value <= spec["maximum"]
    if kind == "boolean":
        return type(value) is bool
    return (kind == "string" and isinstance(value, str) and len(value) <= spec["maxLength"]
            and (not spec.get("minLength") or bool(value.strip()))
            and ("pattern" not in spec or re.fullmatch(spec["pattern"], value) is not None))


def valid(tools, name, args):
    return isinstance(name, str) and name in tools and matches(tools[name]["inputSchema"], args)


def browser(request, path=SOCKET):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(26)
        raw = frame(request)
        if len(raw) > MAX_REQUEST + 4:
            return {"error": "too_large"}
        conn.connect(path)
        conn.sendall(raw)
        with conn.makefile("rb") as stream:
            return receive(stream)


def result(data, error=False):
    return dict(isError=error, content=[dict(type="text", text=json.dumps(data, ensure_ascii=False))])


def failure(code):
    if code not in ERRORS:
        code = "invalid_response"
    return result(dict(error=code, message=ERRORS[code]), True)


class Adapter:
    def __init__(self, adapter, owner):
        if adapter not in CATALOG or not re.fullmatch("[a-z][a-z0-9_]{0,47}", adapter):
            raise ValueError("Unknown adapter")
        self.adapter = adapter
        self.tools = {item["name"]: item for item in CATALOG[adapter]}
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("Missing account binding")
        self.owner = owner

    @cached_property
    def presenter(self):
        # Delay optional formatter imports so one broken formatter cannot prevent startup.
        if (ROOT / "presenters" / (self.adapter + ".py")).is_file():
            return importlib.import_module("presenters." + self.adapter)
        return None

    def request(self, name, args):
        prepare = getattr(self.presenter, "prepare", None)
        if prepare:
            try:
                args = prepare(name, args)
            except (OSError, ValueError) as exc:
                return {"error": str(exc) if str(exc) in ERRORS else "invalid_image"}
            if not valid(self.tools, name, args):
                return {"error": "bad_request"}
        message = dict(adapter=self.adapter, tool=name, args=args, owner=self.owner)
        reply = browser(message)
        if "error" not in reply and reply.get("adapter") != self.adapter:
            return {"error": "adapter_mismatch"}
        return reply

    def call(self, name, args):
        if not valid(self.tools, name, args):
            return failure("bad_request")
        submitting = args.get("dry_run") is False
        uncertain = {"create_doc": "create_unconfirmed", "update_doc": "update_unconfirmed"}.get(
            name, "operation_unconfirmed")
        malformed = uncertain if submitting else "invalid_response"
        try:
            reply = self.request(name,args)
            if "error" in reply:
                if submitting and reply["error"] in ("adapter_mismatch", "invalid_response"):
                    return failure(malformed)
                return failure(reply["error"])
            if self.owner != reply.get("owner"):
                return failure(malformed if submitting else "account_changed")
            data = reply["data"]
            if (name == "create_doc" and submitting and isinstance(data, dict)
                    and data.get("created") is True and data.get("verified") is False):
                details = {key: data.get(key) for key in ("book_id", "doc_id", "slug", "url")}
                if data.get("reason") in ("upload_unavailable", "upload_unconfirmed", "upload_address", "upload_rejected", "version_conflict"):
                    details["reason"] = data["reason"]
                return result(dict(error=uncertain, message=ERRORS[uncertain], created=True, **details), True)
            if not isinstance(data, dict) or (submitting and data.get("verified") is not True):
                return failure(malformed)
            if self.presenter:
                after_write = getattr(self.presenter, "after_write", None)
                if submitting and after_write:
                    after_write(name, self.owner, data)
                try:
                    data = self.presenter.present(name, data, args)
                except ValueError as exc:
                    if str(exc) == "unsupported_format" and not submitting:
                        return failure("unsupported_format")
                    raise
            return result(data)
        except (TimeoutError, EOFError, OSError) as exc:
            if submitting:
                return failure(uncertain)
            return failure("timeout" if isinstance(exc, TimeoutError) else "bridge_offline")
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return failure(malformed)
