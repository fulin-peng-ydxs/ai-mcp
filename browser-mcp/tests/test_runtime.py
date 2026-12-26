from pathlib import Path
import json
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adapter
import server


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
