"""One account-bound adapter. The same browser bridge serves every adapter."""
import importlib
import json
from functools import cached_property
from pathlib import Path
import re
import socket

from native import SOCKET, frame, receive

ROOT = Path(__file__).resolve().parent
CATALOG = json.loads((ROOT / "catalog.json").read_text())

ERRORS = {
    "unknown_adapter": "当前扩展中没有该适配器，请检查构建结果并重载扩展。",
    "adapter_mismatch": "扩展响应与目标系统不匹配，已拦截。",
    "bridge_offline": "请打开 Chrome 并加载浏览器只读助手，必要时点击扩展图标重连。",
    "login_required": "请在安装扩展的 Chrome 中登录目标站点。",
    "bad_request": "请按工具参数定义调用。",
    "account_changed": "站点账号与本机绑定不一致，已停止读取。",
    "out_of_scope": "查询范围或数据标识不匹配，已拦截结果。",
    "forbidden": "当前账号无权读取该内容。",
    "not_found": "未找到目标。",
    "timeout": "请求超时，请稍后再试。",
    "network_error": "无法连接站点，请检查网络和扩展站点权限。",
    "rate_limited": "站点限流，请稍后再试。",
    "unsupported_format": "暂不支持此正文格式。",
    "too_large": "上游数据超出读取上限。",
    "invalid_response": "返回数据异常，请核对站点接口版本。",
}


def valid(tools, name, args):
    if not isinstance(name, str) or name not in tools or not isinstance(args, dict):
        return False
    schema = tools[name]["inputSchema"]
    props = schema["properties"]
    if args.keys() - props.keys() or set(schema["required"]) - args.keys():
        return False
    for key, value in args.items():
        spec = props[key]
        if spec["type"] == "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                return False
        elif spec["type"] == "boolean":
            if type(value) is not bool:
                return False
        elif spec["type"] != "string" or not isinstance(value, str) or not value.strip() or len(value) > spec.get("maxLength", 160):
            return False
        elif "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            return False
    return True


def browser(request, path=SOCKET):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(26)
        raw = frame(request)
        if len(raw) > 16388:
            return {"error": "bad_request"}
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
    def present(self):
        # Delay optional formatter imports so one broken formatter cannot prevent startup.
        if (ROOT / "presenters" / (self.adapter + ".py")).is_file():
            return importlib.import_module("presenters." + self.adapter).present
        return None

    def request(self, name, args):
        message = dict(adapter=self.adapter, tool=name, args=args, owner=self.owner)
        reply = browser(message)
        if "error" not in reply and reply.get("adapter") != self.adapter:
            return {"error": "adapter_mismatch"}
        return reply

    def call(self, name, args):
        if not valid(self.tools, name, args):
            return failure("bad_request")
        try:
            reply = self.request(name,args)
            if "error" in reply:
                return failure(reply["error"])
            if self.owner != reply.get("owner"):
                return failure("account_changed")
            data = reply["data"]
            if not isinstance(data, dict):
                return failure("invalid_response")
            if self.present:
                data = self.present(name, data, args)
            return result(data)
        except TimeoutError:
            return failure("timeout")
        except (EOFError, OSError):
            return failure("bridge_offline")
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return failure("invalid_response")
