"""临时测试对端以隔离目录中的公钥作为独立授权依据。"""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / ".codex-mcp/websocket"))
import pairing


def isolated_store(case):
    values = {}
    class Store:
        def get_password(self, service, account):
            return values.get((service,account))

        def set_password(self, service, account, value):
            values[service,account] = value
    fixture = patch.object(pairing, "system_store", Store)
    fixture.start()
    case.addCleanup(fixture.stop)
    async def worker(folder, request):
        return pairing.key_operation(folder, request)
    runner = patch.object(pairing, "run_worker", worker)
    runner.start()
    case.addCleanup(runner.stop)
    return values


def cleanup_test_key(folder):
    # 只清理测试刚生成的临时 UUID，先确认公私钥匹配。
    path = folder / "agent-public.json"
    if path.exists():
        record = pairing.read_json(path)
        uid = record["agentId"]
        if (folder / "agent-id").read_text().strip() != uid:
            raise AssertionError("unexpected key owner")
        pairing.identity(folder, uid)
        pairing.system_store().delete_password(pairing.SERVICE, uid)


async def accept_agent(ws, folder, url=None):
    local = not url
    url = url or "ws://"+ws.request.headers["Host"]+ws.request.path
    hello = await pairing.frame(ws, 4)
    binding = pairing.check_hello(hello, url, pairing.endpoint_id("test"))
    info = pairing.public_info(folder)
    assert binding["agentId"] == info["agentId"]
    assert pairing.fingerprint(binding["publicKey"]) == info["fingerprint"]
    record = folder / "test-trust.json"
    trusted = pairing.read_json(record)
    assert not trusted or trusted == binding
    challenge = pairing.challenge_for(binding, "auth" if trusted else "pair")
    if local:
        pairing.write_json(pairing.receipt(folder, hello), challenge)
    await ws.send(json.dumps(challenge))
    proof = await pairing.frame(ws, 4)
    pairing.verify(hello, challenge, proof)
    pairing.write_json(record, binding)
    await ws.send(json.dumps(dict(type="authenticated",nonce=challenge["nonce"],scopeId=binding["scopeId"])))
