"""模拟服务的任务归属、事件与重复回执。每个地址和授权范围使用独立数据库。"""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import sqlite3


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Journal:
    def __init__(self, path):
        self.path = path
        path.touch(mode=0o600, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks(
                seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, owner TEXT NOT NULL,
                result_hash TEXT, done INTEGER DEFAULT 0, visible INTEGER DEFAULT 1,
                ack_sent INTEGER DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY, id TEXT NOT NULL, kind TEXT NOT NULL, event TEXT NOT NULL,
                UNIQUE(id,kind))""")
            db.execute("CREATE INDEX IF NOT EXISTS recent ON tasks(visible,seq)")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=1)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def snapshot(self):
        with self.transaction() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT event FROM events ORDER BY seq")]

    @staticmethod
    def append(db, packet):
        event = dict(type="packet", time=datetime.now().isoformat(timespec="milliseconds"), data=packet)
        saved = db.execute("INSERT OR IGNORE INTO events(id,kind,event) VALUES(?,?,?)",
                           (packet["id"], packet["type"], json.dumps(event, ensure_ascii=False)))
        return event if saved.rowcount else None

    def reserve(self, task, binding):
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM tasks WHERE id=?", (task["id"],)).fetchone():
                raise ValueError("任务 ID 已存在，请生成新 ID。")
            old = None
            if db.execute("SELECT count(*) FROM tasks WHERE visible=1").fetchone()[0] >= 100:
                row = db.execute("SELECT id FROM tasks WHERE visible=1 AND done=1 ORDER BY seq LIMIT 1").fetchone()
                if not row:
                    raise ValueError("有 100 个任务未完成，请稍后再发。")
                old = row[0]
                # 淘汰正文仍保留归属和结果摘要。对端可能还没收到最后一次 ACK。
                db.execute("DELETE FROM events WHERE id=?", (old,))
                db.execute("UPDATE tasks SET visible=0 WHERE id=?", (old,))
            db.execute("INSERT INTO tasks(id,owner) VALUES(?,?)", (task["id"], digest(binding)))
            return old, self.append(db, task)

    def record(self, packet, binding):
        key, kind = packet["id"], packet["type"]
        with self.transaction() as db:
            row = db.execute("SELECT owner,result_hash,done,visible,ack_sent FROM tasks WHERE id=?", (key,)).fetchone()
            if not row or row[0] != digest(binding):
                raise ValueError("wrong_owner")
            if kind == "result":
                fingerprint = digest(packet)
                if row[1] and row[1] != fingerprint:
                    raise ValueError("result_conflict")
                if row[1]:
                    return None
                if row[2]:
                    raise ValueError("already_failed")
                db.execute("UPDATE tasks SET result_hash=?,done=1 WHERE id=?", (fingerprint, key))
            elif kind == "ack":
                if not row[1]:
                    raise ValueError("missing_result")
                if row[4]:
                    return None
                db.execute("UPDATE tasks SET ack_sent=1 WHERE id=?", (key,))
            elif kind not in ("accepted", "error") or row[1] or row[2]:
                return None
            elif kind == "error":
                db.execute("UPDATE tasks SET done=1 WHERE id=?", (key,))
            return self.append(db, packet) if row[3] else None
