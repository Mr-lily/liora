"""All inputs are new synthetic examples; no real scripts, names, IDs or uploads."""
import http.client
import importlib.util
import io
import json
import threading
import unittest

from liora.preview import MAX_DOCUMENT_BYTES, preview_doc
from liora.room_scope import script_rooms, uses_room
from liora.server import LocalHTTP
from liora.workspace import Selection, Workspace
from liora.word_v2.docx_reader import DocxSecurityError

class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.w = Workspace()

    def test_rooms_are_isolated_and_shared_requires_opt_in(self):
        self.w.add_script(1, False, "示例 A")
        self.w.add_script(2, False, "示例 B")
        self.w.add_script(1, True, "示例通用")
        self.assertEqual(self.w.state(1, False)["scripts"], ["示例 A"])
        self.assertEqual(self.w.state(2, True)["scripts"], ["示例 B","示例通用"])

    def test_explicit_and_legacy_scope_are_separate(self):
        self.assertEqual(script_rooms(Selection(1,{})), {1,None})
        other=Selection(1,{"_playback_library":{"room_id":2}})
        self.assertEqual(script_rooms(other),{2})
        self.assertTrue(uses_room(other,1))
        self.assertTrue(uses_room(other,2))
        self.assertFalse(uses_room(other,3))

    def test_unreviewed_faq_never_saved(self):
        with self.assertRaises(ValueError):
            self.w.add_faq(1,False,"什么位置？","示例位置。",False)
        self.assertEqual(self.w.state(1,False)["faq_count"],0)

    def test_verified_exact_and_unknown(self):
        self.w.add_faq(1,False,"资料卡放在哪里？","在示例说明页。",True)
        self.assertEqual(self.w.ask(1,False,"资料卡放在哪里")["route"],"approved_exact")
        self.assertEqual(self.w.ask(2,False,"资料卡放在哪里")["route"],"abstain")
        self.assertEqual(self.w.ask(1,False,"另一个问题")["route"],"abstain")
        self.assertEqual(self.w.state(1,False)["scripts"],[])

    def test_typed_fact_must_be_same_field(self):
        self.w.add_faq(1,False,"酒店何时开业？","2019年开业。",True)
        self.assertEqual(self.w.ask(1,False,"酒店是什么时候开业的？")["route"],"approved_typed")
        self.assertEqual(self.w.ask(1,False,"酒店什么时候装修的？")["route"],"abstain")

    def test_conflicts_abstain_and_room_beats_shared(self):
        self.w.add_faq(1,True,"介绍在哪里？","在通用页。",True)
        self.w.add_faq(1,False,"介绍在哪里？","在示例页。",True)
        self.assertEqual(self.w.ask(1,True,"介绍在哪里")["answer"],"在示例页。")
        self.w.add_faq(1,False,"介绍在哪里？","在另一页。",True)
        self.assertEqual(self.w.ask(1,True,"介绍在哪里")["route"],"conflict")

    def test_sentence_preview_never_produces_audio(self):
        self.assertEqual(self.w.rehearsal("欢迎。今天。"),{"sentences":["欢迎。","今天。"],"sound":"none"})

    def test_validation_rejects_wrong_scope_and_empty_text(self):
        with self.assertRaises(ValueError): self.w.state(True,False)
        with self.assertRaises(ValueError): self.w.add_script(3,False,"示例")
        with self.assertRaises(ValueError): self.w.add_script(1,"true","示例")
        with self.assertRaises(ValueError): self.w.add_script(1,False," ")
        with self.assertRaises(ValueError): self.w.add_faq(1,False,"？？","仅示例",True)

class WordTests(unittest.TestCase):
    def test_empty_document_and_unsupported_template_use_no_network(self):
        with self.assertRaises(ValueError): preview_doc(b"","hotel_v1")
        with self.assertRaises(ValueError): preview_doc(b"not a file","unknown")
        with self.assertRaises((ValueError,DocxSecurityError)): preview_doc(b"not a document","hotel_v1")

    @unittest.skipUnless(importlib.util.find_spec("docx"),"Install optional Word dependencies")
    def test_only_source_linked_drafts_are_returned(self):
        from docx import Document
        doc=Document()
        doc.add_heading("开场",1); doc.add_paragraph("欢迎来到今天的示例讲解，我们先看使用说明。")
        doc.add_heading("幕后备注",1); doc.add_paragraph("场控：切换展示图，不要念出这条。")
        doc.add_heading("常见问答",1)
        table=doc.add_table(rows=1,cols=2)
        table.rows[0].cells[0].text="提问";table.rows[0].cells[1].text="回答"
        cells=table.add_row().cells;cells[0].text="服务台在哪里？";cells[1].text="服务台在示例展区。"
        out=io.BytesIO();doc.save(out)
        w=Workspace(); result=preview_doc(out.getvalue(),"hotel_v1"); self.assertTrue(result["draft_only"])
        self.assertTrue(any(x["usage"]=="script" for x in result["items"]))
        self.assertTrue(any(x["usage"]=="faq" and x["status"]!="committable" for x in result["items"]))
        self.assertFalse(any("切换展示图" in x["text"] and x["status"]=="committable" for x in result["items"]))
        self.assertTrue(all(x["sources"] for x in result["items"]))
        self.assertEqual(w.state(1,False)["scripts"],[])

class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http=LocalHTTP()
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True);cls.thread.start()
        cls.port=cls.http.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown();cls.http.server_close();cls.thread.join(4)

    def req(self,method,path,body=None,headers=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=4)
        try:
            conn.request(method,path,body,headers or {})
            r=conn.getresponse()
            return r.status,r.read()
        finally: conn.close()

    def test_health_and_frontend_are_local(self):
        for path in ("/","/app.js","/style.css","/healthz"):
            self.assertEqual(self.req("GET",path)[0],200)
        self.assertEqual(json.loads(self.req("GET","/healthz")[1])["audio"],"mock")
        self.assertEqual(self.req("GET","/missing")[0],404)

    def test_mutations_require_local_ui_session(self):
        payload=json.dumps({"room":1,"shared":False,"body":"本机示例"})
        self.assertEqual(self.req("POST","/api/script",payload,{"Content-Type":"application/json"})[0],403)
        tok=json.loads(self.req("GET","/api/bootstrap")[1])["token"]
        headers={"Content-Type":"application/json","Origin":f"http://127.0.0.1:{self.port}","X-Liora-Session":tok}
        self.assertEqual(self.req("POST","/api/script",payload,headers)[0],200)
        result=self.req("POST","/api/state",json.dumps({"room":1,"shared":False}),headers)
        self.assertIn("本机示例",json.loads(result[1])["scripts"])

if __name__=="__main__":
    unittest.main()
