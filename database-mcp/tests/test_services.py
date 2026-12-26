"""Verify the Java launchers against isolated profiles. No database writes or remote hosts."""
from pathlib import Path
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import contextmanager

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from register_claude import transport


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
        self.write("config/projects/app.json",dict(sources={"dm":["first"]}))

    def write(self,file,value):
        p=self.root/file
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text(json.dumps(value))
        p.chmod(0o600)

    def profile(self,kind,name="first",enabled=True,**options):
        policy=dict(writable=True,writes=["INSERT","UPDATE","DELETE","SET","DEL"],queries=["SELECT","WITH"])
        policy.update(options)
        self.write("config/"+kind+"/"+name+".json",dict(id=name,enabled=enabled,connection={"schema":"TEST","username":"test"},policy=policy))

    @contextmanager
    def service(self,kind,*args):
        with transport(self.root,{"command":str(self.root/(kind+"-mcp")/"run.sh"),"args":args}) as call:
            yield lambda tool,**kw: call(kind+"-mcp",tool,**kw)

    def test_scoped_and_read_only(self):
        with self.service("dm","--project","app","--read-only") as call:
            self.assertEqual(call("list_datasources")["sources"],[dict(id="first",writable=False)])
            with self.assertRaisesRegex(RuntimeError,"source_not_in_project"):
                call("health_check",datasource="second")
            with self.assertRaisesRegex(RuntimeError,"unknown_tool"):
                call("execute_sql",datasource="first",sql="DELETE FROM t WHERE id=1")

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

    def test_disposable_redis_and_read_scope(self):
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
                self.write("config/redis/first.json",dict(id="first", enabled=True,
                    connection=dict(host="127.0.0.1",port=stub.server_address[1],database=0),
                    policy=dict(writable=True,writes=["SET"])))
                self.write("secrets/redis/first.json",{"password":""})
                with self.service("redis","--read-only") as call:
                    self.assertEqual(call("execute_command",datasource="first",command="PING")["value"],"PONG")
                    with self.assertRaisesRegex(RuntimeError,"write_denied"):
                        call("execute_command",datasource="first",command="SET x y")
                with self.service("redis") as call:
                    self.assertTrue(call("set",datasource="first",key="k",value="v")["dry_run"])
                    self.assertEqual(call("set",datasource="first",key="k",value="v",
                        ttl_seconds=30,dry_run=False)["value"],"OK")
                self.assertEqual(received,[[b"PING"],[b"SET",b"k",b"v",b"EX",b"30"]])
            finally:
                stub.shutdown()
                worker.join()
