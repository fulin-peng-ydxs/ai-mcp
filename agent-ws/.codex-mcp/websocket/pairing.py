"""Agent 公钥身份、一次性连接挑战与验证。业务帧只在成功回执之后启用。"""
import asyncio
import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import secrets
import signal
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

SERVICE = "agent-ws/ed25519/v1"
VERSION = "agent-ws/2"
KEY_SECONDS = 12
APPROVAL_SECONDS = 600
CHALLENGE_SECONDS = 30
REFUSALS = {"scope_mismatch", "rejected", "revoked", "identity_conflict", "busy", "expired", "cancelled", "invalid_proof"}


class AuthError(Exception):
    """仅允许本地定义的错误码进入运行状态。"""


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(value, size):
    if not isinstance(value, str) or len(value) > 100:
        raise AuthError("invalid_frame")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise AuthError("invalid_frame") from None
    if len(data) != size or b64(data) != value:
        raise AuthError("invalid_frame")
    return data


def fingerprint(public):
    digest = hashlib.sha256(decode(public, 32)).hexdigest().upper()
    return " ".join(digest[n:n+4] for n in range(0, 64, 4))


def write_json(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path):
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        raise AuthError("invalid_state") from None
    if not isinstance(value, dict) or not value:
        raise AuthError("invalid_state")
    return value


def system_store():
    # 指定系统后端，禁止自动回退到第三方明文文件后端。
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def public_info(folder):
    path = folder / "agent-public.json"
    if not path.exists():
        return dict(state="not_initialized")
    info = read_json(path)
    if (folder / "agent-id").read_text().strip() != info.get("agentId"):
        raise AuthError("identity_conflict")
    return dict(agentId=info["agentId"], algorithm="Ed25519",
                fingerprint=fingerprint(info.get("publicKey")))


def identity(folder, agent_id):
    """仅持有监听锁的进程调用。凭据缺失或损坏时不能替换已配对身份。"""
    # 即使旧监听异常退出，也不允许两个子进程同时创建同一安装的私钥。
    with (folder / "key-store.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _identity(folder, agent_id)


def _identity(folder, agent_id):
    path = folder / "agent-public.json"
    known = read_json(path)
    if known and known.get("agentId") != agent_id:
        raise AuthError("identity_conflict")
    try:
        store = system_store()
        value = store.get_password(SERVICE, agent_id)
        if value is None:
            if known:
                raise AuthError("key_missing")
            value = b64(Ed25519PrivateKey.generate().private_bytes_raw())
            store.set_password(SERVICE, agent_id, value)
            if store.get_password(SERVICE, agent_id) != value:
                raise AuthError("key_store_error")
    except AuthError:
        raise
    except Exception as exc:
        raise AuthError("key_store_error") from exc
    key = Ed25519PrivateKey.from_private_bytes(decode(value, 32))
    info = dict(agentId=agent_id, publicKey=b64(key.public_key().public_bytes_raw()))
    if known and known != info:
        raise AuthError("identity_conflict")
    if not known:
        write_json(path, info)
    return key, info


def ensure_identity(folder, agent_id):
    return identity(folder, agent_id)[1]


def sign_challenge(folder, info, message):
    # 等待配对或长时间在线时不持有私钥。每次签名重新读取，凭据被移除后不能用缓存重连。
    key, actual = identity(folder, info["agentId"])
    if actual != info:
        raise AuthError("identity_conflict")
    return key.sign(message)


def key_operation(folder, request):
    if "message" not in request:
        return ensure_identity(folder, request["agentId"])
    return b64(sign_challenge(folder, request["info"], request["message"].encode("ascii")))


def worker_command():
    return sys.executable, "-I", "-B", str(Path(__file__).resolve())


async def run_worker(folder, request):
    # 钥匙串弹窗或系统服务可能不返回。隔离在短命进程，超时和取消都要回收进程及文件锁。
    process = await asyncio.create_subprocess_exec(
        *worker_command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        data = json.dumps([str(folder), request]).encode()
        try:
            output, _ = await asyncio.wait_for(process.communicate(data), KEY_SECONDS)
        except TimeoutError:
            raise AuthError("key_store_timeout") from None
        if process.returncode:
            raise AuthError("key_store_error")
        try:
            answer = json.loads(output)
            if "error" in answer:
                raise AuthError(answer["error"])
            return answer["result"]
        except (ValueError, TypeError, KeyError):
            raise AuthError("key_store_error") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def sign_connected(ws, folder, info, message):
    signer = asyncio.create_task(run_worker(folder, dict(info=info, message=message.decode("ascii"))))
    closed = asyncio.create_task(ws.wait_closed())
    try:
        done, _ = await asyncio.wait((signer, closed), return_when=asyncio.FIRST_COMPLETED)
        if closed in done:
            raise AuthError("offline")
        return signer.result()
    finally:
        signer.cancel()
        closed.cancel()
        await asyncio.gather(signer, closed, return_exceptions=True)


def endpoint_id(url):
    return hashlib.sha256(url.encode()).hexdigest()


def check_hex(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise AuthError("invalid_frame")


def check_hello(msg, endpoint, scope):
    check_hex(scope)
    if (set(msg) != {"type","protocol","agentType","agentId","publicKey","clientNonce"}
            or msg["type"] != "hello" or msg["protocol"] != VERSION or msg["agentType"] != "CODEX"):
        raise AuthError("invalid_frame")
    uid = msg["agentId"]
    if not isinstance(uid, str) or len(uid) != 36:
        raise AuthError("invalid_frame")
    try:
        parsed = UUID(uid)
    except ValueError:
        raise AuthError("invalid_frame") from None
    if parsed.version != 4 or str(parsed) != uid:
        raise AuthError("invalid_frame")
    check_hex(msg["clientNonce"])
    decode(msg["publicKey"], 32)
    return dict(agentId=uid, publicKey=msg["publicKey"], endpoint=endpoint_id(endpoint), scopeId=scope)


def transcript(hello, challenge):
    # 固定顺序的 ASCII 数组避免不同语言序列化 JSON 对象时产生歧义。
    fields = [VERSION, challenge["purpose"], challenge["endpoint"], challenge["scopeId"],
              hello["agentType"],
              hello["agentId"], hello["publicKey"], hello["clientNonce"], challenge["nonce"]]
    return json.dumps(fields, separators=(",", ":")).encode("ascii")


def challenge_for(binding, purpose):
    return dict(type="challenge", purpose=purpose, endpoint=binding["endpoint"],
                scopeId=binding["scopeId"], nonce=secrets.token_hex(32))


def verify(hello, challenge, proof):
    if (proof.get("type") != "proof" or proof.get("nonce") != challenge["nonce"]
            or set(proof) != {"type","nonce","signature"}):
        raise AuthError("invalid_proof")
    key = Ed25519PublicKey.from_public_bytes(decode(hello["publicKey"], 32))
    try:
        key.verify(decode(proof["signature"], 64), transcript(hello, challenge))
    except InvalidSignature:
        raise AuthError("invalid_proof") from None


async def frame(ws, timeout=CHALLENGE_SECONDS):
    raw = await asyncio.wait_for(ws.recv(), timeout)
    if isinstance(raw, str) and len(raw) <= 2048:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
    raise AuthError("invalid_frame")


def receipt(folder, hello):
    # 本机明文演示没有 TLS 服务器证书，另通过同一用户的私有目录核实本次连接。
    check_hex(hello["clientNonce"])
    return folder / ("local-" + hello["clientNonce"] + ".json")


def check_denied(msg):
    if msg.get("type") == "denied":
        code = msg.get("reason")
        raise AuthError(code if isinstance(code, str) and code in REFUSALS else "denied")


async def authenticate(ws, folder, url, info, report, route, pinned=None):
    hello = dict(type="hello", protocol=VERSION, agentType="CODEX", clientNonce=secrets.token_hex(32), **info)
    report("authenticating")
    await ws.send(json.dumps(hello))
    msg = await frame(ws)
    if msg == {"type": "pending"}:
        report("pending")
        # 人工核对期间只有 WebSocket 保活，连接断开或调度取消会立即中止等待。
        msg = await frame(ws, APPROVAL_SECONDS + 5)
    check_denied(msg)
    if (set(msg) != {"type","purpose","endpoint","scopeId","nonce"} or msg["type"] != "challenge"
            or msg["purpose"] not in ("pair","auth") or msg["endpoint"] != endpoint_id(url)):
        raise AuthError("invalid_challenge")
    check_hex(msg["nonce"])
    binding = check_hello(hello, url, msg["scopeId"])
    # 账号切换与凭据刷新分开。一个监听周期内禁止把未完成的任务切到另一个范围。
    if pinned and pinned != msg["scopeId"]:
        raise AuthError("scope_changed")
    path = folder / f"pair-{route}-{msg['scopeId']}.json"
    saved = read_json(path)
    if saved and saved != binding:
        raise AuthError("identity_conflict")
    if msg["purpose"] == "auth" and not saved:
        raise AuthError("binding_missing")
    if urlsplit(url).scheme == "ws":
        # 随机文件名仅用于此次握手，不能伪造旧回执来接管本机端口。
        local = receipt(folder, hello)
        if read_json(local) != msg:
            raise AuthError("local_peer_unverified")
        local.unlink(missing_ok=True)
    if msg["purpose"] == "pair":
        report("confirming")
        if not saved:
            try:
                write_json(path, binding)
            except OSError as exc:
                raise AuthError("save_failed") from exc
    report("signing")
    signature = await sign_connected(ws, folder, info, transcript(hello, msg))
    await ws.send(json.dumps(dict(type="proof", nonce=msg["nonce"], signature=signature)))
    reply = await frame(ws)
    check_denied(reply)
    if reply != dict(type="authenticated", nonce=msg["nonce"], scopeId=msg["scopeId"]):
        raise AuthError("invalid_receipt")
    return binding


if __name__ == "__main__":
    # 只通过匿名管道返回公钥信息、签名或固定错误码，私钥不离开子进程。
    # 主监听进程被强制接管后，子进程也不能无限占用凭据锁。
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(KEY_SECONDS + 2)
    directory, operation = json.load(sys.stdin)
    try:
        result = dict(result=key_operation(Path(directory), operation))
    except AuthError as error:
        result = dict(error=str(error))
    except OSError:
        result = dict(error="key_store_error")
    json.dump(result, sys.stdout)
