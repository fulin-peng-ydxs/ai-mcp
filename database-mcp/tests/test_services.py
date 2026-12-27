"""Verify the Java launchers against isolated profiles. No database writes or remote hosts."""
from pathlib import Path
import json
import subprocess
import shutil
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from verify_databases import transport


class Services(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for module in ("dm-mcp","taos-mcp","redis-mcp","mcp-core"):
            (self.root/module).mkdir()
            (self.root/module/"target").symlink_to(ROOT/module/"target",target_is_directory=True)
            if module!="mcp-core":
                shutil.copy2(ROOT/module/"run.sh",self.root/module/"run.sh")
        (self.root/"scripts").mkdir()
        shutil.copy2(ROOT/"scripts/database.sh",self.root/"scripts/database.sh")
        for kind in ("dm","redis","taos"):
            for name in ("first","second"):
                self.profile(kind,name)

    def write(self,file,value):
        p=self.root/file
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text(json.dumps(value))
        p.chmod(0o600)

    def profile(self,kind,name="first",enabled=True,**options):
        policy=dict(writable=True,writes=["INSERT","UPDATE","DELETE","SET","DEL"],queries=["SELECT","WITH"])
        policy.update(options)
        self.write("config/"+kind+"/"+name+".json",dict(id=name,enabled=enabled,connection={"schema":"TEST","username":"test"},policy=policy))

    def service(self, kind):
        return transport(self.root, self.root / (kind + "-mcp") / "run.sh")

    def test_launchers_reject_obsolete_restrictions(self):
        for kind in ("dm", "redis", "taos"):
            for args in (["--project", "app"], ["--read-only"]):
                proc = subprocess.run([self.root / (kind + "-mcp") / "run.sh", *args],
                                      cwd=self.root, input=b"", capture_output=True, timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"accept no arguments", proc.stderr)

    def test_policy_is_per_source_and_per_operation(self):
        for kind in ("dm", "taos"):
            self.profile(kind, "first", tools=["health_check"])
            self.profile(kind, "second", writes=["INSERT"])
            with self.service(kind) as call:
                with self.assertRaisesRegex(RuntimeError, "tool_denied"):
                    call("execute_sql", datasource="first", sql="INSERT INTO t VALUES(1)")
                self.assertTrue(call("execute_sql", datasource="second", sql="INSERT INTO t VALUES(1)")["dry_run"])
                with self.assertRaisesRegex(RuntimeError, "write_denied"):
                    call("execute_sql", datasource="second", sql="DELETE FROM t WHERE id=1")
                self.profile(kind, "second", writable=False)
                with self.assertRaisesRegex(RuntimeError, "write_denied"):
                    call("execute_sql", datasource="second", sql="INSERT INTO t VALUES(1)", dry_run=False)

    def test_live_policy_and_identity(self):
        with self.service("dm") as call:
            self.assertEqual(len(call("list_datasources")["sources"]),2)
            self.profile("dm",enabled=False)
            self.assertEqual(call("list_datasources")["sources"][0]["id"],"second")
            for arg in [{},{"datasource":"first"},{"datasource":"../second"},{"datasource":"second","host":"test"}]:
                with self.assertRaises(RuntimeError):
                    call("health_check",**arg)
            self.profile("dm",writable=False)
            with self.assertRaisesRegex(RuntimeError,"write_denied"):
                call("execute_sql",datasource="first",sql="INSERT INTO t VALUES(1)")
            with self.assertRaisesRegex(RuntimeError,"missing_private_file"):
                call("health_check",datasource="first")
            self.assertFalse(call("execute_sql",datasource="second",sql="INSERT INTO t VALUES(1)")["executed"])

    def test_sql_restrictions(self):
        with self.service("dm") as call:
            for sql in ["DELETE FROM t","UPDATE t SET x=1","UPDATE t SET x='WHERE'",
                        "DELETE FROM t WHERE a=1; DELETE FROM t","ALTER TABLE t ADD col INTEGER"]:
                with self.assertRaises(RuntimeError):
                    call("execute_sql",datasource="first",sql=sql)
            for sql in ["DELETE FROM t WHERE id=1","UPDATE t SET x=2 WHERE id=1","INSERT INTO t VALUES(1)"]:
                self.assertTrue(call("execute_sql",datasource="first",sql=sql)["dry_run"])
            self.profile("dm",writes=["ALTER"])
            self.assertFalse(call("execute_sql",datasource="first",sql="ALTER TABLE t ADD col INT")["transactional"])
            for sql in ["UPDATE t SET x=1", "WITH x AS (DELETE FROM t) SELECT * FROM x", "SELECT 1; SELECT 2"]:
                with self.assertRaisesRegex(RuntimeError,"query_only|single_statement"):
                    call("query_sql",datasource="first",sql=sql)

    def test_redis_and_taos(self):
        with self.service("redis") as call:
            self.assertFalse(call("set",datasource="first",key="k",value="v",ttl_seconds=2)["executed"])
            self.assertTrue(call("execute_command",datasource="second",command="DEL k")["dry_run"])
            for command in ["SELECT 2","FLUSHALL","UNLISTED k","KEYS *"]:
                with self.assertRaises(RuntimeError):
                    call("execute_command",datasource="first",command=command)
            self.profile("redis",writable=False)
            with self.assertRaisesRegex(RuntimeError,"write_denied"):
                call("del",datasource="first",key="k")
        self.profile("taos",writes=["INSERT"])
        with self.service("taos") as call:
            self.assertFalse(call("execute_sql",datasource="first",sql="INSERT INTO t VALUES(now,1)")["executed"])
            with self.assertRaisesRegex(RuntimeError,"write_denied"):
                call("execute_sql",datasource="first",sql="DELETE FROM t WHERE id=1")

    def test_redis_live_policy_changes(self):
        import socketserver
        import threading
        received=[]
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                line=self.rfile.readline()
                if not line:
                    return
                parts=[]
                for _ in range(int(line[1:])):
                    n=int(self.rfile.readline()[1:])
                    parts.append(self.rfile.read(n))
                    self.rfile.read(2)
                received.append(parts)
                self.wfile.write(b"+OK\r\n" if parts[0]==b"SET" else b"+PONG\r\n")

        with socketserver.TCPServer(("127.0.0.1",0),Handler) as stub:
            worker=threading.Thread(target=stub.serve_forever,daemon=True)
            worker.start()
            try:
                profile = dict(id="first", enabled=True,
                               connection=dict(host="127.0.0.1", port=stub.server_address[1], database=0),
                               policy=dict(writable=False, writes=["SET"]))
                self.write("config/redis/first.json", profile)
                self.write("secrets/redis/first.json",{"password":""})
                with self.service("redis") as call:
                    self.assertEqual(call("execute_command",datasource="first",command="PING")["value"],"PONG")
                    with self.assertRaisesRegex(RuntimeError,"write_denied"):
                        call("execute_command",datasource="first",command="SET x y")
                    profile["policy"]["writable"] = True
                    self.write("config/redis/first.json", profile)
                    self.assertTrue(call("set",datasource="first",key="k",value="v")["dry_run"])
                    self.assertEqual(call("set",datasource="first",key="k",value="v",
                        ttl_seconds=30,dry_run=False)["value"],"OK")
                self.assertEqual(received,[[b"PING"],[b"SET",b"k",b"v",b"EX",b"30"]])
            finally:
                stub.shutdown()
                worker.join()
