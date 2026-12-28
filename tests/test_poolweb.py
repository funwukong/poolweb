# -*- coding: utf-8 -*-
import gzip, json, os, sqlite3, sys, tempfile, threading, unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import poolweb as pw

CMS_JSON = {
    "code": 1, "pagecount": 1, "total": 3,
    "class": [{"type_id": 1, "type_name": "国产剧"}, {"type_id": 2, "type_name": "动作片"}],
    "list": [
        {"vod_id": 101, "vod_name": "天物觉醒:我能刻印一切魔法", "vod_pic": "https://x/1.jpg",
         "vod_remarks": "全1000集", "vod_year": "2026", "type_name": "短剧"},
        {"vod_id": 102, "vod_name": "示例电影", "vod_pic": "", "vod_remarks": "HD",
         "vod_year": "2023", "type_name": "动作"},
    ],
}
CMS_XML = """<?xml version="1.0" encoding="utf-8"?>
<rss version="5.0"><list page="1" pagecount="1" recordcount="1">
<video><id>201</id><name>XML示例剧</name><type>韩剧</type><pic>https://x/2.jpg</pic>
<note>更新至8集</note><year>2025</year></video></list>
<class><ty id="3">韩剧</ty></class></rss>"""

class MockCMS(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if self.path.startswith("/master4k.m3u8") or self.path.startswith("/master1080.m3u8"):
            res = "3840x2160" if "4k" in self.path else "1920x1080"
            body = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8000000,RESOLUTION=" + res +
                    "\nvariant.m3u8\n").encode()
            self.send_response(200); self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body); return
        if self.path.startswith("/fourk"):
            classes = [{"type_id": 1, "type_name": "4K电影"},
                       {"type_id": 2, "type_name": "国产剧"},
                       {"type_id": 3, "type_name": "蓝光专区"}]
            items = {
                "1": [{"vod_id": 41, "vod_name": "真4K片", "vod_remarks": "4K杜比", "vod_year": "2024", "type_name": "4K电影"},
                      {"vod_id": 42, "vod_name": "假4K片", "vod_remarks": "4K", "vod_year": "2024", "type_name": "4K电影"},
                      {"vod_id": 43, "vod_name": "普通片", "vod_remarks": "HD", "vod_year": "2024", "type_name": "电影"}],
                "2": [{"vod_id": 45, "vod_name": "剧集片", "vod_remarks": "更新至8集", "vod_year": "2024", "type_name": "国产剧"}],
                "3": [{"vod_id": 44, "vod_name": "蓝光未知片", "vod_remarks": "蓝光", "vod_year": "2024", "type_name": "蓝光专区"}],
            }
            if qs.get("ac") == ["detail"]:
                vid = (qs.get("ids") or [""])[0]
                play = {"41": f"第1集${base}/master4k.m3u8",
                        "42": f"第1集${base}/master1080.m3u8",
                        "44": f"第1集${base}/nope.m3u8"}.get(vid, "")
                data = {"code": 1, "list": [{"vod_id": vid, "vod_name": "x",
                        "vod_play_from": "线路1", "vod_play_url": play}]}
            else:
                data = {"code": 1, "pagecount": 1, "total": 5, "class": classes,
                        "list": items.get((qs.get("t") or [""])[0], [])}
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body); return
        if self.path.startswith("/multi"):
            classes = [{"type_id": 1, "type_name": "国产剧"},
                       {"type_id": 2, "type_name": "动作片"},
                       {"type_id": 3, "type_name": "少儿动画"}]
            items = {
                "1": [{"vod_id": 11, "vod_name": "多分类剧集片", "vod_year": "2024", "type_name": "国产剧"}],
                "2": [{"vod_id": 12, "vod_name": "多分类动作片", "vod_year": "2024", "type_name": "动作片"}],
                "3": [{"vod_id": 13, "vod_name": "多分类少儿片", "vod_year": "2024", "type_name": "少儿动画"}],
            }
            data = {"code": 1, "pagecount": 1, "total": 3, "class": classes,
                    "list": items.get((qs.get("t") or [""])[0], [])}
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
        elif self.path.startswith("/xml"):
            body = CMS_XML.encode()
            self.send_response(200); self.send_header("Content-Type", "text/xml")
        else:
            data = dict(CMS_JSON)
            if qs.get("ac") == ["detail"]:
                data = {"code": 1, "list": [dict(CMS_JSON["list"][0],
                        vod_play_from="线路1", vod_play_url="第1集$https://x/1.m3u8")]}
            elif qs.get("t") == ["2"]:
                data = dict(CMS_JSON, list=[CMS_JSON["list"][1]])
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

class TestUnits(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(pw.norm_title("天物覺醒：我能刻印一切魔法 "), "天物觉醒我能刻印一切魔法")
        self.assertEqual(pw.norm_title("ＡＢＣ 123"), "abc123")
        self.assertEqual(pw.norm_title("动漫·共和国"), "动漫共和国")

    def test_cat(self):
        cases = {"短剧":"dj","AI漫剧":"dj","日漫":"dm","动漫":"dm","美剧":"ds","剧情":"ds",
                 "综艺":"zy","国综":"zy","电影":"dy","动作":"dy","少儿":"se","纪录片":"jl",
                 "听书":"ts","全部":"other","猜你想看":"other"}
        for name, cat in cases.items():
            self.assertEqual(pw.map_cat(name), cat, name)

    def test_cms_parse_json_xml(self):
        j = pw.parse_cms_response(json.dumps(CMS_JSON, ensure_ascii=False))
        self.assertEqual(len(j["classes"]), 2); self.assertEqual(len(j["items"]), 2)
        x = pw.parse_cms_response(CMS_XML)
        self.assertEqual(x["items"][0]["title"], "XML示例剧")
        self.assertEqual(x["classes"][0]["name"], "韩剧")

    def test_tvbox_parse(self):
        cfg = json.dumps({"sites": [
            {"key": "a", "name": "CMS源", "type": 1, "api": "https://x/api.php/provide/vod/"},
            {"key": "b", "name": "py源", "type": 3, "api": "https://x/spider.py", "ext": "e1"},
            {"key": "c", "name": "JAR源", "type": 3, "api": "csp_Xxx"},
        ]})
        sites = pw.parse_tvbox_config(cfg, "test")
        self.assertEqual([(s["name"], s["kind"]) for s in sites], [("CMS源", "cms"), ("py源", "py")])

    def test_ssrf_block(self):
        with self.assertRaises(ValueError):
            pw.check_url_allowed("http://169.254.169.254/latest/meta-data/")
        pw.check_url_allowed("http://192.168.1.10:8899/api")  # 局域网允许

class TestE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = pw.PoolDB(os.path.join(self.tmp, "poolweb.db"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCMS)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()

    def test_full_pipeline(self):
        # CMS 源：体检 + 采集
        sid, _ = self.db.add_source("mock CMS", f"http://127.0.0.1:{self.port}/api.php/provide/vod/?ac=list", "cms")
        src = self.db.one("SELECT * FROM sources WHERE id=?", (sid,))
        r = pw.check_source(self.db, src, self.tmp)
        self.assertEqual(r["stages"], {"home": True, "cat": True, "detail": True, "player": True})
        self.assertGreaterEqual(r["health"], 90)
        n = pw.collect_source(self.db, src, self.tmp, pages=2)
        self.assertGreater(n, 0)
        # XML CMS 源
        sid2, _ = self.db.add_source("mock XML", f"http://127.0.0.1:{self.port}/xml", "cms")
        pw.collect_source(self.db, self.db.one("SELECT * FROM sources WHERE id=?", (sid2,)), self.tmp, pages=1)
        # py 蜘蛛源（示例，含与 CMS 同名片验证去重合并）
        spider = os.path.join(os.path.dirname(__file__), "..", "examples", "example_spider.py")
        sid3, _ = self.db.add_source("示例蜘蛛", os.path.abspath(spider), "py")
        src3 = self.db.one("SELECT * FROM sources WHERE id=?", (sid3,))
        r3 = pw.check_source(self.db, src3, self.tmp)
        self.assertTrue(all(r3["stages"].values()), r3)
        pw.collect_source(self.db, src3, self.tmp, pages=2)
        # 去重：天物觉醒 CMS+py 两源合并为一部，srcCount=2
        rows = self.db.q("SELECT * FROM videos WHERE normTitle LIKE '天物觉醒%'")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["srcCount"], 2)
        self.assertEqual(rows[0]["cat"], "dj")
        # 导出快照并校验 schema/计数/meta
        out = os.path.join(self.tmp, "fnstream_source_pool.db.gz")
        counts = pw.export_snapshot(self.db, out)
        raw = gzip.decompress(open(out, "rb").read())
        snap_path = os.path.join(self.tmp, "snap.db")
        open(snap_path, "wb").write(raw)
        con = sqlite3.connect(snap_path)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"sources", "videos", "video_sources", "checks", "meta", "android_metadata"} <= tables)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM checks").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM videos").fetchone()[0], counts["videos"])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM video_sources WHERE detail<>''").fetchone()[0], 0)
        meta = dict(con.execute("SELECT k,v FROM meta"))
        self.assertEqual(meta["generator"], "PoolWeb")
        self.assertEqual(int(meta["videos"]), counts["videos"])
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        cols = [r[1] for r in con.execute("PRAGMA table_info(sources)")]
        self.assertEqual(cols[:3], ["id", "name", "api"])
        self.assertIn("consecFail", cols)
        con.close()
        # 导入快照到新库继续维护
        db2 = pw.PoolDB(os.path.join(self.tmp, "poolweb2.db"))
        res = pw.import_snapshot(db2, open(out, "rb").read())
        self.assertEqual(res["sources"], 3)
        self.assertEqual(db2.stats()["videos"], counts["videos"])

if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestFormats(unittest.TestCase):
    def test_tvbox_lives_jar_warehouse_comment(self):
        cfg = """// 注释
        {"sites":[
          {"name":"CMS源","type":1,"api":"https://x/api.php/provide/vod/"},
          {"name":"py源","type":3,"api":"https://x/a.py","ext":"e"},
          {"name":"JAR源","type":3,"api":"csp_Demo"}],
         "lives":[{"name":"直播","url":"https://x/live.m3u"}],
         "urls":[{"name":"仓1","url":"https://x/cfg.json"}]}"""
        r = pw.parse_any_format(cfg, "test")
        self.assertEqual(r["format"], "TVBox配置")
        self.assertEqual([s["kind"] for s in r["sources"]], ["cms", "py"])
        kinds = {(x["kind"], x["status"]) for x in r["registry"]}
        self.assertIn(("jar", "unsupported"), kinds)
        self.assertIn(("live", "registered"), kinds)
        self.assertEqual(len(r["warehouses"]), 1)

    def test_base64_config(self):
        import base64 as b64
        cfg = json.dumps({"sites": [{"name": "a", "api": "https://x/b.py"}]})
        r = pw.parse_any_format(b64.b64encode(cfg.encode()).decode(), "test")
        self.assertTrue(r["format"].startswith("base64+"))
        self.assertEqual(r["sources"][0]["kind"], "py")

    def test_txt_list_and_single(self):
        r = pw.parse_any_format("木机,https://x/api.php/provide/vod/?ac=list\nhttps://x/spider.py\n直播,https://x/live.m3u", "t")
        self.assertEqual(r["format"], "txt源列表")
        self.assertEqual([s["kind"] for s in r["sources"]], ["cms", "py"])
        self.assertEqual(r["registry"][0]["kind"], "live")
        r2 = pw.parse_any_format("https://x/only.py", "t")
        self.assertEqual(r2["sources"][0]["kind"], "py")

    def test_json_array_and_idj(self):
        arr = json.dumps([{"name": "c1", "api": "https://x/api.php/provide/vod/"},
                          {"name": "p1", "url": "https://x/p.py"}])
        r = pw.parse_any_format(arr, "t")
        self.assertEqual([s["kind"] for s in r["sources"]], ["cms", "py"])
        idj = json.dumps({"plugins": [{"name": "插件A", "type": "cms",
                                        "api": "https://y/api.php/provide/vod/"},
                                       {"name": "插件B", "manifest": {"api": "https://y/b.py"}}]})
        r2 = pw.parse_any_format(idj, "t")
        self.assertEqual(r2["format"], "idj插件订阅")
        self.assertEqual([s["kind"] for s in r2["sources"]], ["cms", "py"])

    def test_m3u_content_registered(self):
        r = pw.parse_any_format("#EXTM3U\n#EXTINF:-1,CCTV1\nhttps://x/1.m3u8\n", "https://x/live.m3u")
        self.assertEqual(r["format"], "m3u直播订阅")
        self.assertEqual(r["sources"], [])
        self.assertEqual(r["registry"][0]["kind"], "live")

    def test_import_parsed_registry_not_in_snapshot(self):
        tmp = tempfile.mkdtemp()
        db = pw.PoolDB(os.path.join(tmp, "p.db"))
        parsed = pw.parse_any_format(json.dumps({"sites": [
            {"name": "J", "api": "csp_X"}],
            "lives": [{"name": "L", "url": "https://x/live.txt"}]}), "t")
        report = pw.import_parsed(db, parsed)
        self.assertEqual(report["registered"], 2)
        out = os.path.join(tmp, "s.db.gz")
        pw.export_snapshot(db, out)
        raw = gzip.decompress(open(out, "rb").read())
        sp = os.path.join(tmp, "s.db"); open(sp, "wb").write(raw)
        con = sqlite3.connect(sp)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("import_registry", tables)
        con.close()


class TestRebuild(unittest.TestCase):
    """1.0.0-rebuild 新增四项：自动删不合格/选中删除/清理重置/多 py 上传。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = pw.PoolDB(os.path.join(self.tmp, "poolweb.db"))

    def _bad_source(self, name="坏源"):
        sid, _ = self.db.add_source(name, f"https://bad.example/{name}.py", "py")
        return sid

    def _mark_checked(self, sid, health, consec, links=(0, 0, 0, 0)):
        self.db.exec("UPDATE sources SET health=?,consecFail=?,lastCheck=?,linkHome=?,linkCat=?,linkDetail=?,linkPlayer=? WHERE id=?",
                     (health, consec, 1798269549134, *links, sid))

    def test_auto_delete_threshold_recovery_switch_unchecked(self):
        s = pw.get_settings(self.db)
        self.assertTrue(s["auto_delete"])  # 默认开
        self.assertEqual((s["health_threshold"], s["consec_threshold"]), (30, 3))
        sid = self._bad_source()
        # 未体检不删
        self.assertIsNone(pw.maybe_auto_delete(self.db, sid, s, self.tmp))
        # 不合格但连续次数未达阈值不删
        self._mark_checked(sid, health=0, consec=2)
        self.assertIsNone(pw.maybe_auto_delete(self.db, sid, s, self.tmp))
        self.assertIsNotNone(self.db.one("SELECT id FROM sources WHERE id=?", (sid,)))
        # 达阈值自动删 + 日志
        self._mark_checked(sid, health=0, consec=3)
        r = pw.maybe_auto_delete(self.db, sid, s, self.tmp)
        self.assertEqual(r["deleted"], 1)
        self.assertIsNone(self.db.one("SELECT id FROM sources WHERE id=?", (sid,)))
        log = self.db.q("SELECT * FROM delete_log WHERE method='auto'")
        self.assertEqual(len(log), 1)
        # 合格恢复清零后不删；开关关不删
        sid2 = self._bad_source("恢复源")
        self._mark_checked(sid2, health=98, consec=0, links=(1, 1, 1, 1))
        self.assertIsNone(pw.maybe_auto_delete(self.db, sid2, s, self.tmp))
        sid3 = self._bad_source("关开关源")
        self._mark_checked(sid3, health=0, consec=9)
        off = pw.save_settings(self.db, {"auto_delete": False})
        self.assertIsNone(pw.maybe_auto_delete(self.db, sid3, off, self.tmp))
        self.assertIsNotNone(self.db.one("SELECT id FROM sources WHERE id=?", (sid3,)))

    def test_selected_delete_shared_srccount(self):
        a, _ = self.db.add_source("A", "https://x/a.py", "py")
        b, _ = self.db.add_source("B", "https://x/b.py", "py")
        for sid in (a, b):
            self.db.upsert_video(sid, {"title": "共享片", "year": "2024", "srcVodId": str(sid)})
        self.db.upsert_video(a, {"title": "独占片", "year": "2024", "srcVodId": "only"})
        p = pw.delete_preview(self.db, [a])
        self.assertEqual((p["count"], p["exclusive_videos"], p["shared_videos"]), (1, 1, 1))
        r = pw.delete_sources(self.db, [a], method="selected", reason="选中批量删除", data_dir=self.tmp)
        self.assertEqual(r["deleted"], 1)
        rows = self.db.q("SELECT title,srcCount FROM videos")
        self.assertEqual([(x["title"], x["srcCount"]) for x in rows], [("共享片", 1)])
        self.assertEqual(len(self.db.q("SELECT * FROM delete_log WHERE method='selected'")), 1)

    def test_clean_scopes_and_reset(self):
        ids = {}
        for name in ("失效", "未体检", "停用", "正常"):
            ids[name], _ = self.db.add_source(name, f"https://x/{name}.py", "py")
        self._mark_checked(ids["失效"], health=0, consec=1)
        self._mark_checked(ids["正常"], health=98, consec=0, links=(1, 1, 1, 1))
        self.db.exec("UPDATE sources SET enabled=0 WHERE id=?", (ids["停用"],))
        self.assertEqual(pw.clean_scope_ids(self.db, "invalid"), [ids["失效"]])
        self.assertEqual(set(pw.clean_scope_ids(self.db, "unchecked")), {ids["未体检"], ids["停用"]})
        self.assertEqual(pw.clean_scope_ids(self.db, "disabled"), [ids["停用"]])
        self.assertEqual(len(pw.clean_scope_ids(self.db, "all")), 4)
        pw.delete_sources(self.db, pw.clean_scope_ids(self.db, "invalid"),
                          method="clean", reason="一键清理", data_dir=self.tmp)
        self.assertEqual(self.db.stats()["sources"], 3)
        # 重置清空：计数全零、设置回默认、上传文件删除
        import base64 as b64
        spider = "class Spider:\n    def homeContent(self, f):\n        return {'class': []}\n"
        pw.upload_py_files(self.db, self.tmp,
                           [{"filename": "s1.py", "data": b64.b64encode(spider.encode()).decode()}])
        pw.save_settings(self.db, {"auto_delete": False, "health_threshold": 50})
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "uploads", "py")))
        pw.reset_all(self.db, self.tmp)
        st = self.db.stats()
        self.assertEqual((st["sources"], st["videos"], st["video_sources"]), (0, 0, 0))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "uploads")))
        s = pw.get_settings(self.db)
        self.assertTrue(s["auto_delete"]); self.assertEqual(s["health_threshold"], 30)
        self.assertEqual(self.db.q("SELECT * FROM delete_log"), [])

    def test_multi_py_upload(self):
        import base64 as b64
        good = ("class Spider:\n"
                "    def homeContent(self, f):\n        return {'class': [{'type_id': '1', 'type_name': '短剧'}], 'list': []}\n"
                "    def categoryContent(self, tid, pg, f, ext):\n        return {'list': [{'vod_id': '1', 'vod_name': '上传片'}], 'pagecount': 1}\n"
                "    def detailContent(self, ids):\n        return {'list': [{'vod_play_from': 'l1', 'vod_play_url': '第1集$https://x/1.m3u8'}]}\n"
                "    def playerContent(self, flag, pid, vip):\n        return {'url': pid}\n")
        files = [
            {"filename": "a.py", "data": b64.b64encode(good.encode()).decode()},
            {"filename": "a.py", "data": b64.b64encode(good.encode()).decode()},  # 同名自动改名
            {"filename": "bad.py", "data": b64.b64encode(b"def broken(:\n").decode()},
            {"filename": "x.txt", "data": b64.b64encode(good.encode()).decode()},
            {"filename": "empty.py", "data": ""},
        ]
        r = pw.upload_py_files(self.db, self.tmp, files)
        self.assertEqual((r["ok_count"], r["fail_count"]), (2, 3))
        self.assertEqual(r["results"][1]["saved_as"], "a_2.py")
        srcs = self.db.q("SELECT name,kind,api FROM sources ORDER BY id")
        self.assertEqual([s["name"] for s in srcs], ["a", "a_2"])
        self.assertTrue(all(s["kind"] == "py" and os.path.isfile(s["api"]) for s in srcs))
        # 上传的蜘蛛走沙盒体检
        src = self.db.one("SELECT * FROM sources WHERE id=?", (r["results"][0]["id"],))
        chk = pw.check_source(self.db, src, self.tmp)
        self.assertTrue(chk["stages"].get("home"), chk)
        # 删上传源连文件删
        pw.delete_sources(self.db, [src["id"]], method="selected", reason="t", data_dir=self.tmp)
        self.assertFalse(os.path.isfile(src["api"]))


class TestHealthSort(unittest.TestCase):
    def test_sort_health_lat_name_unchecked_last(self):
        rows = [
            {"name": "b低", "health": 40, "avgLat": 900, "lastCheck": 1},
            {"name": "a高", "health": 98, "avgLat": 200, "lastCheck": 1},
            {"name": "c未体检", "health": 0, "avgLat": -1, "lastCheck": 0},
            {"name": "d中", "health": 70, "avgLat": 500, "lastCheck": 1},
        ]
        self.assertEqual([r["name"] for r in pw.sort_sources(rows)],
                         ["a高", "d中", "b低", "c未体检"])  # 默认健康降序，未体检最后
        self.assertEqual([r["name"] for r in pw.sort_sources(rows, "health", "asc")],
                         ["b低", "d中", "a高", "c未体检"])
        self.assertEqual([r["name"] for r in pw.sort_sources(rows, "lat", "asc")],
                         ["a高", "d中", "b低", "c未体检"])
        self.assertEqual([r["name"] for r in pw.sort_sources(rows, "lat", "desc")],
                         ["b低", "d中", "a高", "c未体检"])
        self.assertEqual([r["name"] for r in pw.sort_sources(rows, "name", "asc")],
                         ["a高", "b低", "c未体检", "d中"])


class TestCollectCategories(unittest.TestCase):
    """rebuild2：采集时列出可选分类，只采勾选分类。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = pw.PoolDB(os.path.join(self.tmp, "poolweb.db"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCMS)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.cms_id, _ = self.db.add_source(
            "多分类CMS", f"http://127.0.0.1:{self.port}/multi", "cms")
        spider = os.path.join(os.path.dirname(__file__), "..", "examples", "example_spider.py")
        self.py_id, _ = self.db.add_source("示例蜘蛛", os.path.abspath(spider), "py")
        self.bad_id, _ = self.db.add_source(
            "坏CMS", "http://127.0.0.1:9/api.php/provide/vod/", "cms")

    def tearDown(self):
        self.server.shutdown()

    def test_list_categories_grouped_and_failed_marked(self):
        r = pw.list_collect_categories(self.db, self.tmp, timeout=3)
        self.assertEqual(r["sources"], 3)
        groups = {g["cat"]: g for g in r["groups"]}
        # CMS 国产剧->ds、动作片->dy、少儿动画->se；py 热播短剧->dj、日漫->dm
        self.assertEqual(set(groups), {"ds", "dy", "se", "dj", "dm"})
        self.assertEqual(groups["ds"]["raw"], [{"name": "国产剧", "source_count": 1}])
        self.assertEqual(groups["dj"]["entries"][0]["className"], "热播短剧")
        self.assertEqual(groups["dm"]["source_count"], 1)
        # 分类拉取失败的源被标记，不拖垮汇总
        self.assertEqual([f["id"] for f in r["failed"]], [self.bad_id])
        self.assertTrue(r["failed"][0]["error"])
        # 单源只列该源分类
        r1 = pw.list_collect_categories(self.db, self.tmp, ids=[self.py_id])
        self.assertEqual({g["cat"] for g in r1["groups"]}, {"dj", "dm"})
        self.assertEqual(r1["failed"], [])

    def test_collect_only_selected_cms_and_py(self):
        # CMS 只采剧集(ds)：动作/少儿零入库
        src = self.db.one("SELECT * FROM sources WHERE id=?", (self.cms_id,))
        stats = {}
        n = pw.collect_source(self.db, src, self.tmp, pages=3, cat_stats=stats,
                              selection=[{"id": "1", "name": "国产剧", "cat": "ds", "pages": 2}])
        self.assertEqual(n, 1)
        self.assertEqual(stats, {"ds": 1})
        titles = [v["title"] for v in self.db.q("SELECT title FROM videos")]
        self.assertEqual(titles, ["多分类剧集片"])
        # py 只采动漫(dm)：短剧分类与首页推荐短剧都零入库
        src2 = self.db.one("SELECT * FROM sources WHERE id=?", (self.py_id,))
        stats2 = {}
        n2 = pw.collect_source(self.db, src2, self.tmp, pages=3, cat_stats=stats2,
                               selection=[{"id": "dm", "name": "日漫", "cat": "dm", "pages": 1}])
        self.assertEqual(n2, 1)
        self.assertEqual(stats2, {"dm": 1})
        titles = sorted(v["title"] for v in self.db.q("SELECT title FROM videos"))
        self.assertEqual(titles, ["多分类剧集片", "示例动漫"])
        self.assertEqual(self.db.q("SELECT * FROM videos WHERE cat='dj'"), [])

    def test_api_categories_and_job_selection(self):
        import urllib.request
        app = pw.App(self.tmp)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), pw.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, body):
            req = urllib.request.Request(base + path, method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps(body).encode())
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        try:
            home = urllib.request.urlopen(base + "/", timeout=10).read().decode()
            self.assertIn("选择要采集的分类", home)
            self.assertIn("openCatPanel", home)
            cats = post("/api/collect_categories", {"ids": [self.cms_id]})
            self.assertEqual({g["cat"] for g in cats["groups"]}, {"ds", "dy", "se"})
            # 未勾选分类报错
            with self.assertRaises(Exception):
                post("/api/job", {"kind": "collect", "ids": [self.cms_id],
                                  "pages": 1, "selection": []})
            r = post("/api/job", {"kind": "collect", "ids": [self.cms_id], "pages": 3,
                     "selection": [{"sourceId": self.cms_id, "classId": "2",
                                    "className": "动作片", "cat": "dy", "pages": 1}]})
            self.assertEqual(r["started"], "collect")
            import time
            for _ in range(100):
                j = json.loads(urllib.request.urlopen(base + "/api/job", timeout=10).read())
                if not j["running"]:
                    break
                time.sleep(0.1)
            log = "\n".join(j["log"])
            self.assertIn("分类 电影(动作片)", log)
            self.assertIn("各分类采集条数：电影 1", log)
            titles = [v["title"] for v in app.db.q("SELECT title FROM videos")]
            self.assertEqual(titles, ["多分类动作片"])
        finally:
            srv.shutdown()


class Test4K(unittest.TestCase):
    """rebuild3：4K分类预设/只留疑似4K过滤/分辨率验真/删假4K。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = pw.PoolDB(os.path.join(self.tmp, "poolweb.db"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCMS)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.sid, _ = self.db.add_source(
            "4K CMS", f"http://127.0.0.1:{self.port}/fourk", "cms")
        self.src = self.db.one("SELECT * FROM sources WHERE id=?", (self.sid,))

    def tearDown(self):
        self.server.shutdown()

    def test_4k_keywords_and_m3u8_parse(self):
        for name in ("4K电影", "2160P专区", "蓝光原盘", "超清频道", "UHD精选", "４Ｋ 电影"):
            self.assertTrue(pw.is_4k_category(name), name)
        for name in ("国产剧", "动作片", "少儿动画"):
            self.assertFalse(pw.is_4k_category(name), name)
        self.assertTrue(pw.is_suspect_4k({"title": "功夫", "remarks": "杜比视界"}))
        self.assertTrue(pw.is_suspect_4k({"title": "片", "typeName": "UHD"}))
        self.assertFalse(pw.is_suspect_4k({"title": "普通片", "remarks": "HD",
                                           "typeName": "超清"}))  # 超清不算疑似过滤词
        text = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=1920x1080\na.m3u8\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=3840x2160\nb.m3u8\n")
        self.assertEqual(pw.parse_m3u8_resolution(text), (3840, 2160))
        self.assertEqual(pw.parse_m3u8_resolution("#EXTM3U\n#EXTINF:10,\nseg.ts\n"), (0, 0))
        self.assertEqual(pw.parse_play_urls("第1集$https://x/1.m3u8#第2集$https://x/2.m3u8$$$第1集$https://y/1.m3u8"),
                         ["https://x/1.m3u8", "https://y/1.m3u8"])

    def test_4k_preset_data_and_no4k_source(self):
        plain_id, _ = self.db.add_source(
            "普通CMS", f"http://127.0.0.1:{self.port}/multi", "cms")
        r = pw.list_collect_categories(self.db, self.tmp)
        self.assertEqual(r["fourk_entries"], 2)  # 4K电影 + 蓝光专区
        entries = [e for g in r["groups"] for e in g["entries"]]
        self.assertEqual({e["className"] for e in entries if e["is4k"]},
                         {"4K电影", "蓝光专区"})
        self.assertEqual([x["id"] for x in r["sources_without_4k"]], [plain_id])

    def test_collect_only_suspect_4k_filter(self):
        stats = {}
        n = pw.collect_source(
            self.db, self.src, self.tmp, pages=1, only_4k=True, collect_stats=stats,
            selection=[{"id": "1", "name": "4K电影", "cat": "dy", "pages": 1},
                       {"id": "3", "name": "蓝光专区", "cat": "other", "pages": 1}])
        self.assertEqual(n, 3)  # 真4K/假4K/蓝光未知，普通片被过滤
        self.assertEqual(stats["skipped_4k"], 1)
        titles = sorted(v["title"] for v in self.db.q("SELECT title FROM videos"))
        self.assertEqual(titles, ["假4K片", "真4K片", "蓝光未知片"])
        # 默认关：普通采集不受影响
        n2 = pw.collect_source(
            self.db, self.src, self.tmp, pages=1,
            selection=[{"id": "1", "name": "4K电影", "cat": "dy", "pages": 1}])
        self.assertEqual(n2, 3)
        self.assertIn("普通片", [v["title"] for v in self.db.q("SELECT title FROM videos")])

    def test_verify_true_fake_unknown_and_delete_fake(self):
        pw.collect_source(
            self.db, self.src, self.tmp, pages=1, only_4k=True,
            selection=[{"id": "1", "name": "4K电影", "cat": "dy", "pages": 1},
                       {"id": "3", "name": "蓝光专区", "cat": "other", "pages": 1}])
        # 假4K片再挂一个共享源关系，删假条目后片目应保留
        other_id, _ = self.db.add_source("共享源", "https://x/other.py", "py")
        self.db.upsert_video(other_id, {"title": "假4K片", "year": "2024",
                                        "remarks": "4K", "srcVodId": "o1"})
        probe = lambda u: pw.probe_url_resolution(u, timeout=5, use_ffprobe=False)
        counts = pw.verify_4k(self.db, self.tmp, source_ids=[self.sid],
                              concurrency=2, probe=probe)
        self.assertEqual(counts, {"total": 3, "true": 1, "fake": 1, "unknown": 1})
        by_title = {r["title"]: (r["status"], r["width"]) for r in self.db.q(
            "SELECT v.title,vr.status,vr.width FROM verify_results vr"
            " JOIN videos v ON v.vid=vr.vid")}
        self.assertEqual(by_title["真4K片"], ("true", 3840))
        self.assertEqual(by_title["假4K片"], ("fake", 1920))
        self.assertEqual(by_title["蓝光未知片"][0], "unknown")
        # 预览不删，未知不删
        p = pw.delete_fake_4k(self.db, preview=True)
        self.assertEqual((p["fake_entries"], p["orphan_videos"]), (1, 0))
        r = pw.delete_fake_4k(self.db)
        self.assertEqual(r["deleted"], 1)
        titles = {v["title"]: v["srcCount"] for v in self.db.q("SELECT title,srcCount FROM videos")}
        self.assertEqual(titles, {"真4K片": 1, "假4K片": 1, "蓝光未知片": 1})
        self.assertEqual(self.db.stats()["verify"], {"true": 1, "unknown": 1})
        # 导出快照不带验真工作表
        out = os.path.join(self.tmp, "s.db.gz")
        pw.export_snapshot(self.db, out)
        raw = gzip.decompress(open(out, "rb").read())
        sp = os.path.join(self.tmp, "s.db"); open(sp, "wb").write(raw)
        con = sqlite3.connect(sp)
        tables = {x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("verify_results", tables)
        con.close()

    def test_api_4k_ui_filter_and_delete_preview(self):
        import urllib.request
        pw.collect_source(
            self.db, self.src, self.tmp, pages=1, only_4k=True,
            selection=[{"id": "1", "name": "4K电影", "cat": "dy", "pages": 1}])
        probe = lambda u: pw.probe_url_resolution(u, timeout=5, use_ffprobe=False)
        pw.verify_4k(self.db, self.tmp, probe=probe)
        app = pw.App(self.tmp)  # 同数据目录，复用已有库文件
        srv = ThreadingHTTPServer(("127.0.0.1", 0), pw.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, body):
            req = urllib.request.Request(base + path, method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps(body).encode())
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        try:
            home = urllib.request.urlopen(base + "/", timeout=10).read().decode()
            for kw in ("4K预设", "只留疑似4K", "4K验真", "删除假4K条目", "catPreset4k"):
                self.assertIn(kw, home)
            cats = post("/api/collect_categories", {"ids": [self.sid]})
            self.assertEqual(cats["fourk_entries"], 2)
            self.assertEqual(cats["sources_without_4k"], [])
            fake = json.loads(urllib.request.urlopen(
                base + "/api/videos?verify=fake", timeout=10).read())
            self.assertEqual([v["title"] for v in fake["items"]], ["假4K片"])
            self.assertEqual(fake["items"][0]["verify_status"], "fake")
            true = json.loads(urllib.request.urlopen(
                base + "/api/videos?verify=true", timeout=10).read())
            self.assertEqual([v["title"] for v in true["items"]], ["真4K片"])
            p = post("/api/videos/delete_fake4k", {"preview": True})
            self.assertEqual(p["fake_entries"], 1)
        finally:
            srv.shutdown()


class TestSnapshotRenameImportResult(unittest.TestCase):
    """rebuild4：导出改名 fnstream + 导入结果面板数据。"""
    def test_export_name_and_import_result(self):
        tmp = tempfile.mkdtemp()
        db = pw.PoolDB(os.path.join(tmp, "p.db"))
        sid, _ = db.add_source("源A", "https://x/api.php/provide/vod/", "cms")
        db.upsert_video(sid, {"title": "测试片", "year": "2024", "srcVodId": "1"})
        self.assertEqual(pw.SNAPSHOT_FILENAME, "fnstream_source_pool.db.gz")
        self.assertIn("导出 fnstream_source_pool.db.gz", pw.INDEX_HTML)
        self.assertEqual(pw.INDEX_HTML.count("_source_pool.db.gz"), 1)
        self.assertIn('id="importResult"', pw.INDEX_HTML)
        self.assertIn("showImportResult", pw.INDEX_HTML)
        out = os.path.join(tmp, pw.SNAPSHOT_FILENAME)
        pw.export_snapshot(db, out)
        # 旧名文件仍可导入，结果含计数/文件名/旧名提示/片库变化
        db2 = pw.PoolDB(os.path.join(tmp, "p2.db"))
        res = pw.import_snapshot(db2, open(out, "rb").read(), "old_source_pool.db.gz")
        self.assertTrue(res["legacy_name"])
        self.assertIn("fnstream_source_pool.db.gz", res["name_note"])
        self.assertEqual((res["sources"], res["videos"], res["video_sources"]), (1, 1, 1))
        self.assertEqual((res["sources_added"], res["videos_added"],
                          res["video_sources_added"]), (1, 1, 1))
        self.assertEqual(res["library_before"]["videos"], 0)
        self.assertEqual(res["library_after"]["videos"], 1)
        # 重复导入：重复跳过计数
        res2 = pw.import_snapshot(db2, open(out, "rb").read(), pw.SNAPSHOT_FILENAME)
        self.assertFalse(res2["legacy_name"])
        self.assertEqual((res2["sources_added"], res2["duplicate_sources"],
                          res2["videos_added"]), (0, 1, 0))
        # 配置导入结果：新增/重复/登记原因/片库变化
        cfg = json.dumps({"sites": [{"name": "源A", "api": "https://x/api.php/provide/vod/"},
                                    {"name": "源B", "api": "https://y/b.py"},
                                    {"name": "J", "api": "csp_X"}]})
        rep = pw.import_parsed(db2, pw.parse_any_format(cfg, "t"))
        self.assertEqual(rep["format"], "TVBox配置")
        self.assertEqual((rep["added"], rep["duplicate_sources"], rep["registered"]), (1, 1, 1))
        self.assertTrue(any("JAR" in k for k in rep["registry_reasons"]))
        self.assertEqual(rep["library_after"]["sources"], rep["library_before"]["sources"] + 1)


class TestImportFeedbackRebuild5(unittest.TestCase):
    """rebuild5：导入没动静修复。真实样本 atsushi444 tvbox.json 含 # 注释行与
    非法转义 \\'，旧解析掉进 txt 兜底产出垃圾源；多仓 urls 无 sites 导入 0 源。"""
    ATSUSHI_SHAPE = """{
"spider":"./jar/x.jar",
#"spider": "./jar/custom.jar",
"lives":[{"name":"TV","type":0,"url":"https://example.com/tv.m3u"}],
"sites":[
{"key":"a","name":"如意资源","type":1,"api":"https://example.com/api.php/provide/vod/"},
{"key":"b","name":"py源","type":3,"api":"./py/spider.py"},
{"key":"c","name":"磁力","type":3,"api":"csp_BLSGod"},
{"key":"d","name":"XBPQ","type":3,"api":"csp_XBPQ","ext":{"简介":"document.title=\\'&&\\'","规则":"http.*?/play.{0,3}\\\\?[^url]{2,8}=.*"}},
],
"rules":[{"host":"x","rule":["http.*?/play.{0,3}\\\\?[^url]{2,8}=.*"]}]
}"""
    def test_tolerant_tvbox_hash_comment_and_bad_escape(self):
        url = "https://raw.githubusercontent.com/atsushi444/tvbox/refs/heads/main/tvbox.json"
        r = pw.parse_any_format(self.ATSUSHI_SHAPE, url)
        self.assertEqual(r["format"], "TVBox配置")
        self.assertEqual([s["name"] for s in r["sources"]], ["如意资源", "py源"])
        # 相对 py 地址按配置链接补全
        self.assertEqual(r["sources"][1]["api"],
                         "https://raw.githubusercontent.com/atsushi444/tvbox/refs/heads/main/py/spider.py")
        self.assertEqual(r["counts"], {"cms": 1, "py": 1, "jar": 2, "live": 1})
    def test_multiwarehouse_urls_only(self):
        r = pw.parse_any_format(json.dumps(
            {"urls": [{"name": "仓1", "url": "https://example.com/a.json"}]}), "t")
        self.assertEqual(r["format"], "TVBox多仓")
        self.assertEqual(len(r["warehouses"]), 1)
    def test_import_feedback_ui_and_errors(self):
        for kw in ('id="importStatus"', "importBusy", "导入中…", "AbortController",
                   "请求超时（", "impBtn", "请先选择要导入的配置文件",
                   "请先填写配置链接"):
            self.assertIn(kw, pw.INDEX_HTML)
        import urllib.request, urllib.error
        tmp = tempfile.mkdtemp()
        app = pw.App(tmp)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), pw.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, body):
            req = urllib.request.Request(base + path, method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps(body).encode())
            try:
                return 200, json.loads(urllib.request.urlopen(req, timeout=30).read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            # 空输入/未选文件/坏内容/坏链接都明确报错，不静默
            code, d = post("/api/import_config", {"text": "  "})
            self.assertEqual(code, 500); self.assertIn("导入内容为空", d["error"])
            code, d = post("/api/import_config", {"text": '{"foo": 1}'})
            self.assertEqual(code, 500); self.assertIn("未识别出可导入的源", d["error"])
            code, d = post("/api/import_config", {"url": "http://127.0.0.1:1/x.json"})
            self.assertEqual(code, 500); self.assertIn("配置链接拉取失败", d["error"])
            code, d = post("/api/upload_py", {"files": []})
            self.assertEqual(code, 500); self.assertIn("未选择 py 文件", d["error"])
            code, d = post("/api/import_snapshot", {"data": ""})
            self.assertEqual(code, 500); self.assertIn("未选择快照文件", d["error"])
            # 粘贴容错配置导入成功有计数，重复导入报重复不报错
            code, d = post("/api/import_config", {"text": self.ATSUSHI_SHAPE})
            self.assertEqual(code, 200)
            self.assertEqual((d["format"], d["added"], d["registered"]), ("TVBox配置", 2, 3))
            code, d = post("/api/import_config", {"text": self.ATSUSHI_SHAPE})
            self.assertEqual(code, 200)
            self.assertEqual((d["added"], d["duplicate_sources"]), (0, 2))
        finally:
            srv.shutdown()


class TestCjShapeRebuild6(unittest.TestCase):
    """rebuild6：ge6bu6 cj.json 形态（sites type0/1/4 + lives + playUrl 字段变体）
    与 GitHub raw 直连失败镜像兜底。"""
    CJ_SHAPE = json.dumps({"sites": [
        {"key": "a", "name": "独播类", "type": 4, "api": "http://example.com/api/x?do=py"},
        {"key": "b", "name": "采集A", "type": 1, "api": "https://example.com/api.php/provide/vod/?ac=list"},
        {"key": "c", "name": "采集B", "type": 0, "api": "https://example.com/api/xml.php",
         "playUrl": "https://example.com/watch?url="},
    ], "lives": [{"name": "adult", "url": "https://example.com/adult.m3u"}]})
    def test_cj_shape_parse_and_playurl_variant(self):
        r = pw.parse_any_format(self.CJ_SHAPE, "https://raw.githubusercontent.com/ge6bu6/1/refs/heads/main/cj.json")
        self.assertEqual(r["format"], "TVBox配置")
        self.assertEqual(r["counts"], {"cms": 3, "live": 1})
        self.assertEqual(r["sources"][2]["playerUrl"], "https://example.com/watch?url=")
    def test_github_mirror_fallback(self):
        calls = []
        def fake(url, timeout=20):
            calls.append(url)
            if "raw.githubusercontent.com" in url and "gh-proxy" not in url:
                raise TimeoutError("timed out")
            return '{"sites":[{"name":"采集A","type":1,"api":"https://example.com/api.php/provide/vod/"}]}', 200
        text, note = pw.fetch_config_text(
            "https://raw.githubusercontent.com/ge6bu6/1/refs/heads/main/cj.json", fetcher=fake)
        self.assertIn("sites", text)
        self.assertIn("镜像", note)
        self.assertEqual(len(calls), 2)
        # 非 GitHub 链接不走镜像，失败逐路点名
        def fail(url, timeout=20):
            raise OSError("boom")
        with self.assertRaises(ValueError) as cm:
            pw.fetch_config_text("https://example.com/cfg.json", fetcher=fail)
        self.assertIn("粘贴导入", str(cm.exception))


class TestImportRegressionRebuild7(unittest.TestCase):
    """rebuild7：rebuild2 可导入 cj、rebuild6 不行。根因=直连超时 20->12 秒
    放弃慢直连 + 镜像错误页不校验抢先返回。修复=直连 25 秒、内容校验、
    镜像全坏直连重试、前端状态异常不阻断。"""
    URL = "https://raw.githubusercontent.com/ge6bu6/1/refs/heads/main/cj.json"
    CJ = TestCjShapeRebuild6.CJ_SHAPE
    def test_slow_direct_not_abandoned(self):
        calls = []
        def fake(url, timeout=20):
            calls.append((url, timeout))
            if timeout < 15:
                raise TimeoutError("timed out")
            return self.CJ, 200
        text, note = pw.fetch_config_text(self.URL, fetcher=fake)
        self.assertEqual(note, "")
        self.assertEqual(len(calls), 1)  # 直连给足时间，不抢跑镜像
        self.assertGreaterEqual(calls[0][1], 20)
        self.assertEqual(len(pw.parse_any_format(text, self.URL)["sources"]), 3)
    def test_mirror_error_page_skipped(self):
        def fake(url, timeout=20):
            if url == self.URL:
                raise ConnectionError("reset")
            if "gh-proxy.com" in url:
                return "<html><title>502</title>error</html>", 200
            if "ghfast" in url:
                return '{"error":"not found"}', 200
            return self.CJ, 200
        text, note = pw.fetch_config_text(self.URL, fetcher=fake)
        self.assertIn("mirror.ghproxy.com", note)
        self.assertEqual(len(pw.parse_any_format(text, self.URL)["sources"]), 3)
    def test_mirrors_bad_direct_retry(self):
        state = {"direct": 0}
        def fake(url, timeout=20):
            if url == self.URL:
                state["direct"] += 1
                if state["direct"] == 1:
                    raise TimeoutError("slow")
                return self.CJ, 200
            return "<html>blocked</html>", 200
        text, note = pw.fetch_config_text(self.URL, fetcher=fake)
        self.assertEqual(note, "")
        self.assertEqual(state["direct"], 2)
    def test_looks_importable(self):
        self.assertTrue(pw._looks_importable(self.CJ, self.URL))
        self.assertFalse(pw._looks_importable("<html>502</html>", self.URL))
        self.assertFalse(pw._looks_importable('{"error":"x"}', self.URL))
        self.assertFalse(pw._looks_importable('{"sites":[]}', self.URL))
        self.assertTrue(pw._looks_importable(
            '{"sites":[{"name":"j","api":"csp_X"}]}', self.URL))

