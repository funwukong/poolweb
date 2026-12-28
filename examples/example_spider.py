# -*- coding: utf-8 -*-
"""示例 py 蜘蛛：演示 TVBox Spider 接口，返回固定数据（不联网）。"""

class Spider:
    def init(self, ext=""):
        self.ext = ext

    def getName(self):
        return "示例蜘蛛"

    def homeContent(self, filter=False):
        return {
            "class": [
                {"type_id": "dj", "type_name": "热播短剧"},
                {"type_id": "dm", "type_name": "日漫"},
            ],
            "list": [
                {"vod_id": "home1", "vod_name": "首页推荐短剧", "vod_pic": "https://example.com/h.jpg",
                 "vod_remarks": "全80集", "vod_year": "2026", "type_name": "短剧"},
            ],
        }

    def categoryContent(self, tid, pg, filter=False, extend=None):
        data = {
            "dj": [
                {"vod_id": "d1", "vod_name": "天物觉醒：我能刻印一切魔法", "vod_pic": "https://example.com/1.jpg",
                 "vod_remarks": "全1000集", "vod_year": "2026"},
                {"vod_id": "d2", "vod_name": "示例短剧二", "vod_pic": "", "vod_remarks": "更新至50集", "vod_year": "2025"},
            ],
            "dm": [
                {"vod_id": "a1", "vod_name": "示例动漫", "vod_pic": "https://example.com/a.jpg",
                 "vod_remarks": "全12集", "vod_year": "2024"},
            ],
        }
        lst = data.get(str(tid), []) if int(pg) == 1 else []
        return {"list": lst, "page": int(pg), "pagecount": 1, "total": len(lst)}

    def detailContent(self, ids):
        return {"list": [{
            "vod_id": ids[0], "vod_name": "示例", "vod_play_from": "示例线路",
            "vod_play_url": "第1集$https://example.com/1.m3u8#第2集$https://example.com/2.m3u8",
        }]}

    def playerContent(self, flag, id, vipFlags=None):
        return {"parse": 0, "url": id}
