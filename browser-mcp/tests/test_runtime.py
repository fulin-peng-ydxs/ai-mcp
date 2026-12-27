from pathlib import Path
import json
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adapter
import server
import settings


class Runtime(unittest.TestCase):
    def test_cross_adapter_reply(self):
        for label in ['other',None]:
            reply = dict(adapter=label,owner='account',data={'private':True})
            with patch.object(adapter,'browser',return_value=reply):
                result = adapter.Adapter('yuque','account').call('health_check',{})
                self.assertTrue(result['isError'])
                self.assertEqual(json.loads(result['content'][0]['text'])['error'],'adapter_mismatch')
                self.assertNotIn('private',str(result))

    def test_missing_or_ambiguous_settings(self):
        for cfg in [{}, {"unknown":{"enabled":True,"owner":"test"}},
                    {"yuque":{"enabled":True}}, {"yuque":{"enabled":"false"}},
                    {"yuque":{"enabled":True,"owner":" "}}]:
            with self.assertRaises(ValueError):
                server.BrowserMCP(cfg)
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder) / "adapters.json"
            f.write_text('{"yuque":{},"yuque":{}}')
            f.chmod(0o600)
            with self.assertRaises(ValueError):
                server.read_settings(f)
            f.write_text('{}')
            f.chmod(0o644)
            with self.assertRaises(ValueError):
                server.read_settings(f)

    def test_write_permission_is_bound_to_private_configuration(self):
        request = dict(adapter="yuque", tool="update_doc", args={}, owner="reader", writeAllowed=True)
        for options in [dict(), dict(write_tools=["get_doc"]), dict(write_tools=["update_doc"],owner="other"),
                        dict(write_tools=["update_doc"],enabled=False), dict(write_tools="update_doc")]:
            config = dict(enabled=True, owner="reader")
            config.update(options)
            with patch.object(settings, "read_settings", return_value={"yuque":config}):
                forged = dict(request)
                settings.authorize(forged)
                self.assertFalse(forged.get("writeAllowed"))
        with patch.object(settings, "read_settings", side_effect=PermissionError):
            settings.authorize(request)
            self.assertFalse(request["writeAllowed"])

    def test_independent_write_permissions(self):
        writable = [t["name"] for t in adapter.CATALOG["yuque"] if not t["annotations"]["readOnlyHint"]]
        for allowed in writable:
            config = dict(enabled=True, owner="reader", write_tools=[allowed])
            with patch.object(settings, "read_settings", return_value={"yuque": config}):
                for tool in writable:
                    request = dict(adapter="yuque", tool=tool, args={}, owner="reader", writeAllowed=True)
                    settings.authorize(request)
                    self.assertEqual(request["writeAllowed"], tool == allowed)

    def test_partial_creation_reports_only_known_identifiers(self):
        args = dict(book_id=7, title="new", text="test", dry_run=False, preview_id="0"*36)
        ref = dict(book_id=7, doc_id=10, slug="abc", url="https://www.yuque.com/a/b/abc")
        data = dict(created=True, verified=False, secret="hidden", **ref)
        service = adapter.Adapter("yuque","reader")
        with patch.object(adapter, "browser", return_value=dict(adapter="yuque",owner="reader",data=data)):
            reply = service.call("create_doc", args)
            self.assertTrue(reply["isError"])
            error = json.loads(reply["content"][0]["text"])
            self.assertEqual(error["error"], "create_unconfirmed")
            self.assertTrue(error["created"])
            self.assertNotIn("secret", error)
            self.assertTrue(ref.items() <= error.items())
        with patch.object(adapter, "browser", side_effect=TimeoutError) as transport:
            reply = service.call("create_doc", args)
            self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "create_unconfirmed")
            transport.assert_called_once()

    def test_unconfirmed_write_on_transport_failure(self):
        args = dict(book_id=7, doc_id=9, slug="note", text="new", dry_run=False, preview_id="0"*36)
        for exc in [TimeoutError(), EOFError(), OSError(), ValueError()]:
            with patch.object(adapter, "browser", side_effect=exc) as transport:
                reply = adapter.Adapter("yuque","reader").call("update_doc", args)
                self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "update_unconfirmed")
                transport.assert_called_once()
        for data in [{}, {"verified":False}, {"verified":"yes"}]:
            with patch.object(adapter, "browser", return_value=dict(adapter="yuque",owner="reader",data=data)):
                reply = adapter.Adapter("yuque","reader").call("update_doc", args)
                self.assertEqual(json.loads(reply["content"][0]["text"])["error"], "update_unconfirmed")

    def test_collision(self):
        sample = adapter.CATALOG['yuque'][0]
        catalog = {"a_b":[dict(sample,name="c")], "a":[dict(sample,name="b_c")]}
        with patch.dict(adapter.CATALOG, catalog), self.assertRaises(ValueError):
            server.BrowserMCP({name:dict(owner="account", enabled=True) for name in catalog})

    def test_errors_are_isolated(self):
        app = server.BrowserMCP({"yuque":dict(enabled=True,owner="reader")})
        reply = dict(adapter="yuque",owner="reader",data={"logged_in":True})
        with patch.object(adapter, "browser", side_effect=[RuntimeError("sensitive"), reply]):
            error = app.call("yuque_health_check", {})
            self.assertTrue(error["isError"])
            self.assertNotIn("sensitive",str(error))
            self.assertFalse(app.call("yuque_health_check", {})["isError"])

    def test_account_is_bound_before_first_call(self):
        service = adapter.Adapter("yuque","a")
        with patch.object(adapter,"browser",side_effect=[
            dict(adapter="yuque",owner=owner,data={"logged_in":True}) for owner in ["b","a"]
        ]) as transport:
            self.assertTrue(service.call("health_check",{})["isError"])
            self.assertFalse(service.call("health_check",{})["isError"])
            self.assertEqual([c.args[0]["owner"] for c in transport.call_args_list],["a","a"])

    def test_disallowed_arguments_do_not_reach_transport(self):
        with patch.object(adapter,'browser') as transport:
            s = adapter.Adapter('yuque','account')
            self.assertTrue(s.call('health_check',{'adapter':'another'})['isError'])
            self.assertTrue(s.call('get_doc',{'book_id':1,'slug':'../x'})['isError'])
            self.assertTrue(s.call('update',{})['isError'])
            transport.assert_not_called()
        with self.assertRaises(ValueError):
            adapter.Adapter('../server','account')
