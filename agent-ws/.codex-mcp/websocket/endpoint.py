"""WebSocket 地址、握手请求头与本地队列的关联。"""
import hashlib
import json
import os
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

from inventory import valid_path


# Codex MCP 启动时注入字符串；缺少任一项时使用下列默认值。
DEFAULT_ENV = {
    "WS_URL": "ws://127.0.0.1:1897/ws",
    "WS_HEADERS": "{}",
    "WS_LOOPBACK_ONLY": "false",
    "WS_OPEN_SECONDS": "8",
    "WS_PING_SECONDS": "20",
    "WS_RETRY_SECONDS": "30",
    "WS_RESULT_RETRY_SECONDS": "30",
    "WS_WAIT_SECONDS": "86400",
    "WS_HEARTBEAT_SECONDS": "60",
    "WS_HEARTBEAT_TIMEOUT_SECONDS": "240",
    "WS_RECOVERY_TIMEOUT_SECONDS": "600",
    "WS_AUTO_RELEASE_UNKNOWN": "false",
    "WS_ON_TIMEOUT": "renew",
    "WS_MAX_PENDING": "500",
    "WS_MAX_CONCURRENCY": "3",
    "WS_RETENTION_DAYS": "7",
    "WS_TOKEN_ENV": "",
    "WS_REPORT_ENABLED": "true",
    "WS_REPORT_SECONDS": "300",
    "WS_CODEX_BIN": "",
    "WS_REPORT_PROJECTS": "null",
}


def _unique_headers(items):
    headers = dict(items)
    if len(headers) != len(items):
        raise ValueError("duplicate header")
    return headers


def config(env=None):
    """仅使用传入的环境变量和内置默认值，不从文件加载业务参数。"""
    source = os.environ if env is None else env
    values = {key: source.get(key, default) for key, default in DEFAULT_ENV.items()}

    def number(name, maximum):
        value = values[name].strip()
        if not re.fullmatch(r"[0-9]{1,6}", value) or not 1 <= int(value) <= maximum:
            raise ValueError(f"{name} must be between 1 and {maximum}")
        return int(value)

    restricted = values["WS_LOOPBACK_ONLY"].strip().lower()
    if restricted not in ("true", "false", "1", "0"):
        raise ValueError("WS_LOOPBACK_ONLY must be true or false")
    action = values["WS_ON_TIMEOUT"].strip().lower()
    release = values["WS_AUTO_RELEASE_UNKNOWN"].strip().lower()
    if release not in ("true", "false", "1", "0"):
        raise ValueError("WS_AUTO_RELEASE_UNKNOWN must be true or false")
    if action not in ("exit", "renew"):
        raise ValueError("WS_ON_TIMEOUT must be exit or renew")
    try:
        headers = json.loads(values["WS_HEADERS"], object_pairs_hook=_unique_headers)
    except (ValueError, RecursionError):
        raise ValueError("WS_HEADERS must be a JSON object with unique keys") from None
    connection = dict(
        url=values["WS_URL"],
        headers=headers,
        loopback_only=restricted in ("true", "1"),
        open_seconds=number("WS_OPEN_SECONDS", 600),
        ping_seconds=number("WS_PING_SECONDS", 600),
        retry_max_seconds=number("WS_RETRY_SECONDS", 600),
        result_retry_seconds=number("WS_RESULT_RETRY_SECONDS", 600),
        token_env=values["WS_TOKEN_ENV"],
    )
    validate_connection(connection)
    listener = dict(
        wait_seconds=number("WS_WAIT_SECONDS", 86400),
        heartbeat_seconds=number("WS_HEARTBEAT_SECONDS", 600),
        heartbeat_timeout_seconds=number("WS_HEARTBEAT_TIMEOUT_SECONDS", 3600),
        recovery_timeout_seconds=number("WS_RECOVERY_TIMEOUT_SECONDS", 86400),
        auto_release_unknown=release in ("true", "1"),
        on_timeout=action,
        max_pending=number("WS_MAX_PENDING", 10000),
        max_concurrency=number("WS_MAX_CONCURRENCY", 64),
        retention_days=number("WS_RETENTION_DAYS", 365),
    )
    if listener["heartbeat_timeout_seconds"] < 3 * listener["heartbeat_seconds"]:
        raise ValueError("WS_HEARTBEAT_TIMEOUT_SECONDS must be at least 3 * WS_HEARTBEAT_SECONDS")
    report_enabled = values["WS_REPORT_ENABLED"].strip().lower()
    if report_enabled not in ("true", "false", "1", "0"):
        raise ValueError("WS_REPORT_ENABLED must be true or false")
    # 拒绝旧配置，避免已有安装无提示地换成另一身份并回传旧队列。
    if source.get("WS_AGENT_ID"):
        raise ValueError("WS_AGENT_ID is no longer supported; remove it to use the installation UUID")
    binary = values["WS_CODEX_BIN"]
    if binary and not valid_path(binary):
        raise ValueError("invalid WS_CODEX_BIN")
    try:
        mapping = json.loads(values["WS_REPORT_PROJECTS"], object_pairs_hook=_unique_headers)
        if mapping is not None:
            if not isinstance(mapping, dict):
                raise ValueError()
            for path, key in mapping.items():
                if (not valid_path(path) or os.path.normpath(path) != path or not isinstance(key, str)
                        or len(key) > 240 or (key and not re.fullmatch(
                            r"[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*", key))
                        or any(part in (".", "..") for part in key.split("/"))):
                    raise ValueError()
    except (ValueError, RecursionError):
        raise ValueError("invalid WS_REPORT_PROJECTS") from None
    interval = number("WS_REPORT_SECONDS", 86400)
    if interval < 30:
        raise ValueError("WS_REPORT_SECONDS must be at least 30")
    listener.update(report_enabled=report_enabled in ("true", "1"),
                    report_projects=mapping, report_seconds=interval, codex_bin=binary)
    return connection, listener


# 由 WebSocket 客户端生成的字段，手动重复传入可能破坏握手。
RESERVED = {"host", "connection", "upgrade", "content-length", "transfer-encoding",
            "proxy-authorization", "proxy-connection"}


def validate_connection(settings):
    url = settings.get("url")
    if not isinstance(url, str) or re.search(r"[\s\x00-\x1f\x7f#\\]", url):
        raise ValueError("invalid WS_URL")
    uri = urlsplit(url)
    if (uri.scheme not in ("ws", "wss") or not uri.hostname or uri.username is not None
            or uri.netloc.endswith(":") or uri.port == 0):
        raise ValueError("invalid WS_URL")
    restricted = settings.setdefault("loopback_only", False)
    if type(restricted) is not bool:
        raise ValueError("WS_LOOPBACK_ONLY must be boolean")
    if restricted or uri.scheme == "ws":
        # 只信任回环 IP 字面量，防止域名在校验后解析到其他地址。
        try:
            local = ip_address(uri.hostname).is_loopback
        except ValueError:
            local = False
        if not local and not restricted:
            raise ValueError("WS_URL must use wss:// outside loopback")
        if not local:
            raise ValueError("WS_LOOPBACK_ONLY requires a loopback IP")

    headers = settings.setdefault("headers", {})
    if not isinstance(headers, dict) or len(headers) > 16:
        raise ValueError("invalid WS_HEADERS")
    names = set()
    for key, value in headers.items():
        name = key.lower()
        if (not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}", key)
                or name in RESERVED or name.startswith("sec-websocket-") or name in names
                or not isinstance(value, str) or not re.fullmatch(r"[ -~]{1,4096}", value)):
            raise ValueError("invalid WS_HEADERS entry")
        names.add(name)
    env = settings.setdefault("token_env", "")
    if not isinstance(env, str) or (env and not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", env)):
        raise ValueError("invalid WS_TOKEN_ENV")
    if env and "authorization" in names:
        raise ValueError("configure either WS_TOKEN_ENV or Authorization in WS_HEADERS")


def handshake_headers(settings):
    headers = dict(settings["headers"])
    if settings["token_env"]:
        token = os.getenv(settings["token_env"], "")
        if not re.fullmatch(r"[!-~]{1,4096}", token):
            raise ValueError("missing or invalid WebSocket bearer token")
        headers["Authorization"] = "Bearer " + token
    return headers


def route_id(url, headers=None):
    # 路由提示仅作额外隔离。授权依据始终是服务端确认的 scopeId，不能使用可轮换的令牌。
    tenant = next((v.strip() for k, v in (headers or {}).items() if k.lower() == "tenant-id"), "")
    return hashlib.sha256(json.dumps([url, tenant], separators=(",", ":")).encode()).hexdigest()


def binding_id(binding):
    return hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()


def queue_file(folder, url, headers=None, *, binding=None, pending=False):
    route = route_id(url, headers)
    if binding:
        key = binding_id(binding)
    elif pending:
        key = "unbound"
    else:
        # 仅供离线查看与管理。网络收发永远按本次已认证的绑定重新计算队列。
        marker = folder / f"last-{route}.json"
        key = json.loads(marker.read_bytes()) if marker.exists() else "unbound"
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}|unbound", key):
            raise ValueError("invalid queue reference")
    return folder / f"queue-{route}-{key}.sqlite"
