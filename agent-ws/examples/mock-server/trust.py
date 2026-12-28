"""本机演示服务的单执行端配对状态机。只有本机管理员可授权。"""
import asyncio
import json
import secrets

from websockets.exceptions import ConnectionClosed

import pairing


class Trust:
    def __init__(self, state, url, notify):
        self.folder = state
        state.mkdir(mode=0o700, exist_ok=True)
        self.path = state / ("mock-" + pairing.endpoint_id(url) + ".json")
        self.url = url
        self.notify = notify
        self.record = pairing.read_json(self.path)
        self.binding = self.record.get("binding")
        self.status = self.record.get("status", "idle")
        if self.record and (not self.binding or self.status not in ("trusted","rejected","revoked")):
            raise pairing.AuthError("invalid_state")
        self.socket = self.decision = None
        self.revision = secrets.token_hex(16)

    def view(self):
        info = dict(status=self.status, revision=self.revision)
        if self.binding:
            info.update(agentId=self.binding["agentId"],
                        fingerprint=pairing.fingerprint(self.binding["publicKey"]))
        return info

    def persist(self, status):
        record = dict(binding=self.binding, status=status)
        pairing.write_json(self.path, record)
        self.record = record

    async def change(self, status):
        self.revision = secrets.token_hex(16)
        self.status = status
        await self.notify()

    def allowed(self, ws):
        return self.socket is ws and self.status == "trusted"

    async def decide(self, data):
        # 旧标签页、重复点击、重连前的审批均不得授予新连接。
        if data.get("revision") != self.revision:
            return False
        op = data.get("action")
        if self.status == "pending" and op in ("approve","reject"):
            if self.decision.done() or not self.socket:
                return False
            if op == "approve" and data.get("fingerprint") != self.view()["fingerprint"]:
                return False
            if op == "reject":
                self.persist("rejected")
            self.decision.set_result(op)
        elif self.status == "trusted" and op == "revoke":
            self.persist("revoked")
            ws = self.socket
            await self.change("revoked")
            if ws:
                await ws.close(1008, "revoked")
        elif self.status in ("revoked", "rejected") and op == "review" and not self.socket:
            # 解除拦截只允许重新申请，不自动恢复授权。
            self.path.unlink()
            self.binding = None
            self.record = {}
            await self.change("idle")
        elif self.status == "confirming" and op == "cancel":
            ws = self.socket
            await self.change("cancelled")
            if ws:
                await ws.close(1008, "cancelled")
        else:
            return False
        return True

    async def approval(self, ws):
        self.decision = asyncio.get_running_loop().create_future()
        await ws.send('{"type":"pending"}')
        await self.change("pending")
        # 等待人工审批时任何额外应用消息（含抢先提交的 proof）都不能被缓存到认证后处理。
        premature = asyncio.create_task(ws.recv())
        try:
            done, _ = await asyncio.wait([premature, self.decision], timeout=600,
                                         return_when=asyncio.FIRST_COMPLETED)
            if premature in done:
                raise pairing.AuthError("invalid_frame")
            if not done:
                raise pairing.AuthError("expired")
            if self.decision.result() != "approve":
                raise pairing.AuthError("rejected")
        finally:
            premature.cancel()
            await asyncio.gather(premature, return_exceptions=True)

    async def admit(self, ws):
        hello = await pairing.frame(ws, 8)
        binding = pairing.check_hello(hello, self.url)
        if self.binding and self.binding != binding:
            raise pairing.AuthError("identity_conflict")
        if self.status in ("revoked", "rejected"):
            raise pairing.AuthError(self.status)
        if self.socket:
            raise pairing.AuthError("busy")
        self.socket = ws
        self.binding = binding
        purpose = "auth" if self.status == "trusted" else "pair"
        if purpose == "pair":
            await self.approval(ws)
        await self.change("confirming" if purpose == "pair" else "authenticating")
        challenge = pairing.challenge_for(binding, purpose)
        local = pairing.receipt(self.folder, hello)
        pairing.write_json(local, challenge)
        try:
            await ws.send(json.dumps(challenge))
            proof = await pairing.frame(ws)
            pairing.verify(hello, challenge, proof)
        finally:
            local.unlink(missing_ok=True)
        if self.status not in ("confirming", "authenticating"):
            raise pairing.AuthError("cancelled")
        if purpose == "pair":
            self.persist("trusted")
        await ws.send(json.dumps(dict(type="authenticated", nonce=challenge["nonce"])))
        self.status = "trusted"
        self.revision = secrets.token_hex(16)

    async def release(self, ws):
        if self.socket is ws:
            self.socket = self.decision = None
            self.binding = self.record.get("binding")
            await self.change(self.record.get("status", "idle"))

    async def authenticate(self, ws):
        try:
            await self.admit(ws)
            return True
        except (pairing.AuthError, TimeoutError, OSError) as exc:
            reason = str(exc) if isinstance(exc, pairing.AuthError) else "expired"
            try:
                await ws.send(json.dumps(dict(type="denied", reason=reason)))
                await ws.close(1008, reason)
            except ConnectionClosed:
                pass
            return False
        except ConnectionClosed:
            return False
