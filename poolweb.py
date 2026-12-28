#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PoolWeb - 源池体检/采集/去重/快照导出工具（纯标准库零依赖）。

启动: python3 poolweb.py --port 8899
浏览器打开 http://127.0.0.1:8899
"""
import argparse, base64, gzip, hashlib, html, io, json, os, re, shutil, signal
import sqlite3, subprocess, sys, tempfile, threading, time, unicodedata
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0-rebuild6"
SNAPSHOT_FILENAME = "fnstream_source_pool.db.gz"
MAX_SPIDER_BYTES = 2 * 1024 * 1024
MAX_CONFIG_BYTES = 10 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 200 * 1024 * 1024
BLOCKED_HOSTS = {"169.254.169.254", "metadata.google.internal", "100.100.100.200", "metadata"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS android_metadata (locale TEXT);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS sources (
id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', api TEXT NOT NULL DEFAULT '',
ext TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'py', playerUrl TEXT NOT NULL DEFAULT '',
origin TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, health REAL NOT NULL DEFAULT 0,
avail24 REAL NOT NULL DEFAULT -1, avgLat INTEGER NOT NULL DEFAULT -1, p95Lat INTEGER NOT NULL DEFAULT -1,
linkHome INTEGER NOT NULL DEFAULT -1, linkCat INTEGER NOT NULL DEFAULT -1,
linkDetail INTEGER NOT NULL DEFAULT -1, linkPlayer INTEGER NOT NULL DEFAULT -1,
lastOk INTEGER NOT NULL DEFAULT -1, lastCheck INTEGER NOT NULL DEFAULT 0, lastDeep INTEGER NOT NULL DEFAULT 0,
lastErrKind TEXT NOT NULL DEFAULT '', lastErrMsg TEXT NOT NULL DEFAULT '',
estTotal INTEGER NOT NULL DEFAULT -1, lastVodTime TEXT NOT NULL DEFAULT '',
consecFail INTEGER NOT NULL DEFAULT 0, createdAt INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS videos (
vid TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', normTitle TEXT NOT NULL DEFAULT '',
year TEXT NOT NULL DEFAULT '', pic TEXT NOT NULL DEFAULT '', cat TEXT NOT NULL DEFAULT 'other',
typeName TEXT NOT NULL DEFAULT '', remarks TEXT NOT NULL DEFAULT '', vodTime TEXT NOT NULL DEFAULT '',
srcCount INTEGER NOT NULL DEFAULT 0, lastSeen INTEGER NOT NULL DEFAULT 0, firstSeen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS video_sources (
id INTEGER PRIMARY KEY, vid TEXT NOT NULL, sourceId INTEGER NOT NULL, srcVodId TEXT NOT NULL DEFAULT '',
title TEXT NOT NULL DEFAULT '', pic TEXT NOT NULL DEFAULT '', remarks TEXT NOT NULL DEFAULT '',
vodTime TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '', detailAt INTEGER NOT NULL DEFAULT 0,
lastSeen INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS checks (
id INTEGER PRIMARY KEY, sourceId INTEGER NOT NULL, ts INTEGER NOT NULL,
mode TEXT NOT NULL DEFAULT 'fast', ok INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT '',
lat INTEGER NOT NULL DEFAULT 0, httpCode INTEGER NOT NULL DEFAULT 0,
errKind TEXT NOT NULL DEFAULT '', errMsg TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_checks_sid_ts ON checks(sourceId, ts);
CREATE INDEX IF NOT EXISTS idx_checks_ts ON checks(ts);
CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled, health DESC);
CREATE INDEX IF NOT EXISTS idx_videos_cat_seen ON videos(cat, lastSeen DESC);
CREATE INDEX IF NOT EXISTS idx_videos_norm ON videos(normTitle, year);
CREATE INDEX IF NOT EXISTS idx_vs_sid ON video_sources(sourceId);
CREATE INDEX IF NOT EXISTS idx_vs_vid ON video_sources(vid);
"""

# ---------------- 归一与分类 ----------------
_TRAD = str.maketrans({
'劇':'剧','動':'动','畫':'画','綜':'综','藝':'艺','電':'电','紀':'纪','錄':'录','聽':'听','書':'书',
'兒':'儿','國':'国','陸':'陆','韓':'韩','愛':'爱','懸':'悬','驚':'惊','戰':'战','爭':'争','歡':'欢',
'樂':'乐','風':'风','雲':'云','龍':'龙','鳳':'凤','門':'门','開':'开','關':'关','時':'时','間':'间',
'這':'这','個':'个','們':'们','來':'来','還':'还','過':'过','對':'对','發':'发','現':'现','後':'后',
'裡':'里','麼':'么','為':'为','與':'与','無':'无','萬':'万','長':'长','頭':'头','實':'实','點':'点',
'擊':'击','殺':'杀','劍':'剑','俠':'侠','靈':'灵','夢':'梦','緣':'缘','絕':'绝','雙':'双','飛':'飞',
'驚':'惊','嚇':'吓','貓':'猫','覺':'觉','醒':'醒','魚':'鱼','鳥':'鸟','馬':'马','車':'车','鐵':'铁','銀':'银','錢':'钱',
})

def norm_title(title):
    s = unicodedata.normalize("NFKC", str(title or "")).translate(_TRAD).lower()
    s = re.sub(r"[\s\-_·•:：,，.。!！?？'\"“”‘’()（）\[\]【】<>《》/\\|~`@#$%^&*+=;；]+", "", s)
    return s

def make_vid(norm, year):
    return "v" + hashlib.sha1(f"{norm}|{year or ''}".encode("utf-8")).hexdigest()[:20]

_CAT_RULES = [
    ("dj", ["短剧", "漫剧", "微短剧", "竖屏剧"]),
    ("ts", ["听书", "有声", "小说", "广播剧", "音频"]),
    ("se", ["少儿", "儿童", "亲子", "幼儿"]),
    ("jl", ["纪录", "纪实", "documentary"]),
    ("dm", ["动漫", "日漫", "国漫", "美漫", "动画", "特摄", "番剧", "anime"]),
    ("zy", ["综艺", "国综", "真人秀", "脱口秀", "晚会"]),
    ("ds", ["剧集", "电视剧", "美剧", "日剧", "韩剧", "陆剧", "港剧", "台剧", "英剧", "泰剧", "剧情", "连续剧", "国产剧", "海外剧", "热播剧"]),
    ("dy", ["电影", "动作", "喜剧", "恐怖", "爱情", "悬疑", "战争", "科幻", "犯罪", "惊悚", "奇幻", "武侠", "古装", "灾难", "西部", "歌舞", "movie", "film"]),
]

def map_cat(type_name, title=""):
    t = unicodedata.normalize("NFKC", str(type_name or "")).translate(_TRAD).lower()
    for cat, kws in _CAT_RULES:
        for kw in kws:
            if kw.lower() in t:
                return cat
    return "other"

CAT_NAMES = {"dj": "短剧", "ds": "剧集", "dm": "动漫", "zy": "综艺", "dy": "电影",
             "se": "少儿", "jl": "纪录片", "ts": "听书", "other": "其他"}
CAT_ORDER = ["dj", "ds", "dm", "zy", "dy", "se", "jl", "ts", "other"]

# ---------------- 4K 采集：分类预设与疑似过滤 ----------------
_4K_CAT_KWS = ("4k", "2160", "蓝光", "超清", "uhd")
_4K_ITEM_KWS = ("4k", "2160", "uhd", "蓝光", "杜比")

def _norm_kw_text(s):
    return re.sub(r"[\s\-_·•]+", "",
                  unicodedata.normalize("NFKC", str(s or "")).translate(_TRAD).lower())

def is_4k_category(name):
    """原始分类名是否疑似 4K 分类（4K/2160/蓝光/超清/UHD）。"""
    t = _norm_kw_text(name)
    return any(kw in t for kw in _4K_CAT_KWS)

def is_suspect_4k(item):
    """条目标题/备注/typeName 是否含 4K/2160/UHD/蓝光/杜比。"""
    t = _norm_kw_text(" ".join(str(item.get(k) or "")
                               for k in ("title", "remarks", "typeName")))
    return any(kw in t for kw in _4K_ITEM_KWS)

# ---------------- 网络（SSRF 基础防护） ----------------
def check_url_allowed(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https"):
        raise ValueError(f"不支持的协议: {p.scheme}")
    host = (p.hostname or "").lower()
    if host in BLOCKED_HOSTS or host.startswith("169.254."):
        raise ValueError("禁止访问云元数据地址")
    return url

def http_get(url, timeout=20, max_bytes=MAX_CONFIG_BYTES, headers=None):
    check_url_allowed(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 PoolWeb/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("响应过大")
        return data, r.status, r.headers.get_content_charset() or "utf-8"

def fetch_text(url, timeout=20, max_bytes=MAX_CONFIG_BYTES):
    data, code, charset = http_get(url, timeout, max_bytes)
    for enc in (charset, "utf-8", "gb18030"):
        try:
            return data.decode(enc), code
        except Exception:
            continue
    return data.decode("utf-8", "replace"), code

GITHUB_MIRRORS = ("https://gh-proxy.com/", "https://ghfast.top/", "https://mirror.ghproxy.com/")
def _looks_importable(text, origin=""):
    """校验拉回的内容形态是否可导入，防止镜像/网关的 HTML 错误页、
    错误 JSON 被当配置接受（rebuild6 回归：直连慢被放弃后镜像错误页
    抢先返回，解析 0 源，导入看起来不行）。"""
    if not text or not text.strip():
        return False
    low = text.lstrip()[:200].lower()
    if low.startswith(("<!doctype", "<html", "<head", "<body")):
        return False
    try:
        parsed = parse_any_format(text, origin)
    except Exception:
        return False
    if parsed.get("sources") or parsed.get("warehouses"):
        return True
    # 只有登记项的合法形态（纯 jar/lives 的 TVBox、m3u 直播）也接受；
    # txt 兜底解析出的登记多为错误页碎片，不接受
    return bool(parsed.get("registry")) and parsed.get("format") not in (
        "unknown", "txt源列表", "单个源地址")

def fetch_config_text(url, fetcher=None):
    """导入配置拉取：直连优先且给足时间（rebuild2 口径 20 秒，这里 25 秒）；
    GitHub 链接直连明确失败/超时/内容形态不对时才走镜像兜底，
    每路返回都校验内容形态，错误页不接受、继续下一路；
    镜像全失败后直连重试一次。返回 (text, 说明)；全失败逐路点名。"""
    fetcher = fetcher or fetch_text
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    is_github = host in ("raw.githubusercontent.com", "github.com")
    attempts = [(url, "直连", 25)]
    if is_github:
        attempts += [(m + url, "镜像 " + urllib.parse.urlparse(m).hostname, 10)
                     for m in GITHUB_MIRRORS]
        attempts.append((url, "直连重试", 25))
    errs = []
    for u, label, timeout in attempts:
        try:
            text, _ = fetcher(u, timeout=timeout)
            if not text or not text.strip():
                errs.append(f"{label}返回空内容")
                continue
            if not _looks_importable(text, url):
                errs.append(f"{label}返回内容无法识别（疑似错误页，已跳过）")
                continue
            return text, ("" if label.startswith("直连")
                          else f"直连失败，已通过{label}拉取")
        except Exception as e:
            errs.append(f"{label}失败（{type(e).__name__}: {e}）")
    raise ValueError("配置链接拉取失败：" + "；".join(errs) +
                     "。可改用粘贴导入或下载文件后导入文件")

# ---------------- 数据库 ----------------
class PoolDB:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        with self.lock:
            self.con.executescript(SCHEMA)
            self.con.execute("CREATE TABLE IF NOT EXISTS import_registry (id INTEGER PRIMARY KEY, name TEXT, api TEXT, kind TEXT, status TEXT, reason TEXT, origin TEXT, createdAt INTEGER)")
            self.con.execute("CREATE TABLE IF NOT EXISTS poolweb_settings (k TEXT PRIMARY KEY, v TEXT NOT NULL DEFAULT '')")
            self.con.execute("CREATE TABLE IF NOT EXISTS delete_log (id INTEGER PRIMARY KEY, ts INTEGER, method TEXT, reason TEXT, sourceName TEXT, sourceApi TEXT, exclusive INTEGER, shared INTEGER)")
            # 4K 验真结果（工作表，导出快照时剔除）：按 video_sources 关系记录
            self.con.execute("CREATE TABLE IF NOT EXISTS verify_results (id INTEGER PRIMARY KEY, videoSourceId INTEGER UNIQUE, vid TEXT, sourceId INTEGER, status TEXT, width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, playUrl TEXT DEFAULT '', reason TEXT DEFAULT '', checkedAt INTEGER DEFAULT 0)")
            if not self.con.execute("SELECT 1 FROM android_metadata").fetchone():
                self.con.execute("INSERT INTO android_metadata(locale) VALUES('en_US')")
            self.con.commit()

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def exec(self, sql, args=()):
        with self.lock:
            cur = self.con.execute(sql, args)
            self.con.commit()
            return cur.lastrowid

    def add_source(self, name, api, kind, ext="", origin="", player_url=""):
        now = int(time.time() * 1000)
        exist = self.one("SELECT id FROM sources WHERE api=? AND name=?", (api, name))
        if exist:
            return exist["id"], False
        sid = self.exec(
            "INSERT INTO sources(name,api,ext,kind,playerUrl,origin,enabled,createdAt) VALUES(?,?,?,?,?,?,1,?)",
            (name or api, api, ext or "", kind, player_url or "", origin or "", now))
        return sid, True

    def upsert_video(self, source_id, item):
        title = str(item.get("title") or "").strip()
        if not title:
            return False
        norm = norm_title(title)
        year = str(item.get("year") or "").strip()[:4]
        if not re.fullmatch(r"\d{4}", year or ""):
            year = ""
        now = int(time.time() * 1000)
        row = self.one("SELECT vid FROM videos WHERE normTitle=? AND year=?", (norm, year))
        if not row and not year:
            row = self.one("SELECT vid FROM videos WHERE normTitle=? LIMIT 1", (norm,))
        if row:
            vid = row["vid"]
            with self.lock:
                self.con.execute(
                    "UPDATE videos SET lastSeen=?, pic=CASE WHEN pic='' THEN ? ELSE pic END,"
                    " remarks=CASE WHEN ?<>'' THEN ? ELSE remarks END WHERE vid=?",
                    (now, item.get("pic") or "", item.get("remarks") or "",
                     item.get("remarks") or "", vid))
                self.con.commit()
        else:
            vid = make_vid(norm, year)
            clash = self.one("SELECT normTitle,year FROM videos WHERE vid=?", (vid,))
            if clash and (clash["normTitle"], clash["year"]) != (norm, year):
                vid = "v" + hashlib.sha1(f"{norm}|{year}|{source_id}|{title}".encode()).hexdigest()[:20]
            type_name = str(item.get("typeName") or "")
            self.exec(
                "INSERT OR IGNORE INTO videos(vid,title,normTitle,year,pic,cat,typeName,remarks,srcCount,lastSeen,firstSeen)"
                " VALUES(?,?,?,?,?,?,?,?,0,?,?)",
                (vid, title, norm, year, item.get("pic") or "", map_cat(type_name, title),
                 type_name, item.get("remarks") or "", now, now))
        src_vod_id = str(item.get("srcVodId") or "")
        if src_vod_id:
            exist = self.one("SELECT id FROM video_sources WHERE sourceId=? AND srcVodId=?",
                             (source_id, src_vod_id))
        else:
            exist = self.one("SELECT id FROM video_sources WHERE sourceId=? AND vid=?",
                             (source_id, vid))
        with self.lock:
            if exist:
                self.con.execute("UPDATE video_sources SET vid=?,pic=?,remarks=?,lastSeen=? WHERE id=?",
                                 (vid, item.get("pic") or "", item.get("remarks") or "", now, exist["id"]))
            else:
                self.con.execute(
                    "INSERT INTO video_sources(vid,sourceId,srcVodId,pic,remarks,lastSeen) VALUES(?,?,?,?,?,?)",
                    (vid, source_id, src_vod_id, item.get("pic") or "", item.get("remarks") or "", now))
            self.con.execute(
                "UPDATE videos SET srcCount=(SELECT COUNT(DISTINCT sourceId) FROM video_sources WHERE vid=?) WHERE vid=?",
                (vid, vid))
            self.con.commit()
        return True

    def stats(self):
        return {
            "sources": self.one("SELECT COUNT(*) n FROM sources")["n"],
            "enabled": self.one("SELECT COUNT(*) n FROM sources WHERE enabled=1")["n"],
            "videos": self.one("SELECT COUNT(*) n FROM videos")["n"],
            "video_sources": self.one("SELECT COUNT(*) n FROM video_sources")["n"],
            "cats": self.q("SELECT cat,COUNT(*) n FROM videos GROUP BY cat ORDER BY n DESC"),
            "verify": {r["status"]: r["n"] for r in self.q(
                "SELECT status,COUNT(*) n FROM verify_results GROUP BY status")},
        }

# ---------------- TVBox 配置导入 ----------------
def guess_kind(api, site_type=None):
    a = str(api or "").lower().split("?")[0]
    if a.endswith(".py"):
        return "py"
    return "cms"

def parse_tvbox_config(text, origin=""):
    text = text.strip()
    # 去掉常见注释行
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    cfg = json.loads(text)
    sites = cfg.get("sites") or []
    out = []
    for s in sites:
        if not isinstance(s, dict):
            continue
        api = str(s.get("api") or "").strip()
        if not api:
            continue
        if api.startswith("csp_"):
            continue  # JAR 蜘蛛不支持，跳过
        ext = s.get("ext") or ""
        if not isinstance(ext, str):
            ext = json.dumps(ext, ensure_ascii=False)
        out.append({
            "name": str(s.get("name") or s.get("key") or api),
            "api": api, "kind": guess_kind(api, s.get("type")),
            "ext": ext, "origin": origin,
            "playerUrl": str(s.get("playerUrl") or s.get("playUrl") or s.get("play_url") or ""),
        })
    return out

# ---------------- 苹果 CMS ----------------
def cms_url(api, params):
    parts = urllib.parse.urlparse(api)
    query = dict(urllib.parse.parse_qsl(parts.query))
    query.update({k: str(v) for k, v in params.items()})
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(query)))

def _vod_item(v, type_name=""):
    return {
        "title": v.get("vod_name") or v.get("name") or "",
        "srcVodId": v.get("vod_id") or v.get("id") or "",
        "pic": v.get("vod_pic") or v.get("pic") or "",
        "remarks": v.get("vod_remarks") or v.get("note") or "",
        "year": v.get("vod_year") or v.get("year") or "",
        "typeName": v.get("type_name") or type_name or "",
        "playUrl": v.get("vod_play_url") or "",
    }

def parse_cms_response(text):
    """返回 {classes:[{id,name}], items:[...], pagecount:int, total:int}，兼容 JSON/XML。"""
    t = text.strip()
    if t.startswith("{") or t.startswith("["):
        data = json.loads(t)
        classes = [{"id": str(c.get("type_id")), "name": str(c.get("type_name") or "")}
                   for c in (data.get("class") or []) if isinstance(c, dict)]
        items = [_vod_item(v) for v in (data.get("list") or []) if isinstance(v, dict)]
        return {"classes": classes, "items": items,
                "pagecount": int(data.get("pagecount") or 1), "total": int(data.get("total") or len(items))}
    # XML
    root = ET.fromstring(t)
    classes, items = [], []
    for c in root.iter("ty"):
        classes.append({"id": c.get("id") or "", "name": (c.text or "").strip()})
    pagecount, total = 1, 0
    for lst in root.iter("list"):
        pagecount = int(lst.get("pagecount") or 1)
        total = int(lst.get("recordcount") or 0)
    for v in root.iter("video"):
        def g(tag):
            e = v.find(tag)
            return (e.text or "").strip() if e is not None and e.text else ""
        items.append({"title": g("name"), "srcVodId": g("id"), "pic": g("pic"),
                      "remarks": g("note"), "year": g("year"), "typeName": g("type"),
                      "playUrl": ""})
    return {"classes": classes, "items": items, "pagecount": pagecount, "total": total or len(items)}

def cms_fetch(api, params, timeout=20):
    text, code = fetch_text(cms_url(api, params), timeout=timeout)
    return parse_cms_response(text), code

# ---------------- py 蜘蛛沙盒（进程级隔离） ----------------
SPIDER_RUNNER = r'''
import importlib.util, inspect, json, sys, os
spider_path, ext, mode, arg_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
arg = json.loads(arg_json) if arg_json else {}
def emit(obj): print(json.dumps(obj, ensure_ascii=False), flush=True)
try:
    spec = importlib.util.spec_from_file_location("poolweb_spider", spider_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls = getattr(mod, "Spider", None)
    if cls is None:
        for v in vars(mod).values():
            if inspect.isclass(v) and v.__name__.lower().endswith("spider"):
                cls = v; break
    if cls is None:
        emit({"ok": False, "errKind": "no_spider_class", "errMsg": "未找到 Spider 类"}); sys.exit(0)
    sp = cls()
    for init_name in ("init",):
        fn = getattr(sp, init_name, None)
        if fn:
            try: fn(ext)
            except TypeError: fn()
    def call(name, *a):
        fn = getattr(sp, name, None)
        if fn is None: raise AttributeError(name)
        try: return fn(*a)
        except TypeError:
            # 逐个减少参数重试，兼容不同签名
            for n in range(len(a)-1, -1, -1):
                try: return fn(*a[:n])
                except TypeError: continue
            raise
    if mode == "check":
        stages = {}
        home = call("homeContent", False)
        classes = (home or {}).get("class") or []
        stages["home"] = bool(home is not None)
        first_id = None; sample = None
        if classes:
            tid = classes[0].get("type_id")
            cat = call("categoryContent", tid, 1, False, {})
            lst = (cat or {}).get("list") or []
            stages["cat"] = True
            if lst: first_id = lst[0].get("vod_id")
        else:
            stages["cat"] = False
        if first_id is not None:
            det = call("detailContent", [first_id])
            dl = (det or {}).get("list") or []
            stages["detail"] = bool(dl)
            play = ""
            if dl:
                play = dl[0].get("vod_play_from") or ""
                urls = dl[0].get("vod_play_url") or ""
                stages["player"] = bool(urls)
                if urls and play:
                    first = urls.split("$$$")[0].split("#")[0]
                    pid = first.split("$")[-1] if "$" in first else first
                    try:
                        pr = call("playerContent", play.split("$$$")[0], pid, [])
                        stages["player"] = bool(pr and (pr.get("url") or pr.get("parse") is not None))
                    except Exception:
                        pass  # 已有播放地址即算 player 通
            else:
                stages["player"] = False
        else:
            stages["detail"] = False; stages["player"] = False
        emit({"ok": True, "stages": stages,
              "classes": [{"id": str(c.get("type_id")), "name": str(c.get("type_name") or "")} for c in classes]})
    elif mode == "classes":
        home = call("homeContent", False)
        classes = (home or {}).get("class") or []
        emit({"ok": True, "classes": [{"id": str(c.get("type_id")), "name": str(c.get("type_name") or "")}
                                      for c in classes if isinstance(c, dict)]})
    elif mode == "detail":
        det = call("detailContent", [arg.get("id")])
        dl = (det or {}).get("list") or []
        urls = []
        if dl:
            flags = str(dl[0].get("vod_play_from") or "").split("$$$")
            groups = str(dl[0].get("vod_play_url") or "").split("$$$")
            for gi, group in enumerate(groups):
                flag = flags[gi] if gi < len(flags) else ""
                eps = [e for e in group.split("#") if e]
                if not eps:
                    continue
                first = eps[0]
                pid = first.split("$", 1)[1] if "$" in first else first
                url = pid
                try:
                    pr = call("playerContent", flag, pid, [])
                    if pr and pr.get("url"):
                        url = str(pr["url"])
                except Exception:
                    pass  # 解析失败就用详情里的原始地址
                if url:
                    urls.append(url)
        emit({"ok": True, "urls": urls})
    elif mode == "collect":
        pages = int(arg.get("pages") or 3)
        selected = arg.get("selected")  # [{id,name,pages}]，None=全部
        sel_pages = {}
        if selected is not None:
            sel_pages = {str(s.get("id")): max(1, int(s.get("pages") or pages)) for s in selected}
        home = call("homeContent", False)
        classes = (home or {}).get("class") or []
        if selected is not None:
            classes = [c for c in classes if str(c.get("type_id")) in sel_pages]
        emit({"type": "classes", "classes": [{"id": str(c.get("type_id")), "name": str(c.get("type_name") or "")} for c in classes]})
        # 首页推荐也采集（选分类时由父进程按分类过滤）
        for v in ((home or {}).get("list") or []):
            emit({"type": "item", "typeName": v.get("type_name") or "", "item": v, "home": True})
        for c in classes:
            tid, tname = c.get("type_id"), str(c.get("type_name") or "")
            cat_pages = sel_pages.get(str(tid), pages)
            for pg in range(1, cat_pages + 1):
                try:
                    cat = call("categoryContent", tid, pg, False, {})
                except Exception as e:
                    emit({"type": "cat_error", "typeName": tname, "errMsg": str(e)[:200]}); break
                lst = (cat or {}).get("list") or []
                for v in lst:
                    emit({"type": "item", "typeName": tname, "item": v})
                emit({"type": "progress", "typeName": tname, "classId": str(tid), "page": pg, "count": len(lst)})
                pagecount = int((cat or {}).get("pagecount") or pg)
                if not lst or pg >= pagecount:
                    break
        emit({"type": "done", "ok": True})
except ModuleNotFoundError as e:
    emit({"ok": False, "errKind": "missing_dependency", "errMsg": f"缺少第三方库: {e.name}"})
except Exception as e:
    emit({"ok": False, "errKind": type(e).__name__, "errMsg": str(e)[:500]})
'''

def download_spider(api, data_dir, timeout=30):
    if os.path.isfile(api):  # 本地路径（手动添加/测试）
        if os.path.getsize(api) > MAX_SPIDER_BYTES:
            raise ValueError("蜘蛛文件过大")
        return os.path.abspath(api)
    check_url_allowed(api)
    data, code, _ = http_get(api, timeout=timeout, max_bytes=MAX_SPIDER_BYTES)
    spider_dir = os.path.join(data_dir, "spiders")
    os.makedirs(spider_dir, exist_ok=True)
    path = os.path.join(spider_dir, hashlib.sha1(api.encode()).hexdigest()[:16] + ".py")
    with open(path, "wb") as f:
        f.write(data)
    return path

def run_spider(spider_path, ext, mode, arg=None, timeout=120, on_line=None, cancel=None):
    """在隔离子进程运行蜘蛛。进程级隔离：独立进程组+超时强杀+rlimit+临时工作目录+环境清理。
    注意：这不是强沙盒，蜘蛛仍有当前用户的文件/网络权限，见 README。"""
    workdir = tempfile.mkdtemp(prefix="poolweb-spider-")
    runner = os.path.join(workdir, "runner.py")
    with open(runner, "w", encoding="utf-8") as f:
        f.write(SPIDER_RUNNER)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": workdir,
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}

    def preexec():
        os.setsid()
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_CPU, (max(10, timeout), max(10, timeout) + 5))
            resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 * 1024, 50 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
        except Exception:
            pass
    proc = subprocess.Popen(
        [sys.executable, runner, spider_path, ext or "", mode, json.dumps(arg or {})],
        cwd=workdir, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, preexec_fn=preexec if os.name == "posix" else None)
    results, total_bytes = [], 0
    start = time.time()
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("已取消")
            if time.time() - start > timeout:
                raise TimeoutError(f"蜘蛛运行超时({timeout}s)")
            line = proc.stdout.readline()
            if not line:
                break
            total_bytes += len(line)
            if total_bytes > 200 * 1024 * 1024:
                raise ValueError("蜘蛛输出过大")
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue  # 蜘蛛自身的 print 噪音忽略
            results.append(obj)
            if on_line:
                on_line(obj)
        proc.wait(timeout=5)
    except BaseException:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try: proc.kill()
            except Exception: pass
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return results

# ---------------- 体检与采集 ----------------
def health_score(stages, avg_lat):
    score = 0
    weights = {"home": 30, "cat": 30, "detail": 25, "player": 15}
    for k, w in weights.items():
        if stages.get(k):
            score += w
    if avg_lat and avg_lat > 5000:
        score -= 15
    elif avg_lat and avg_lat > 2000:
        score -= 8
    elif avg_lat and avg_lat > 1000:
        score -= 3
    return max(0, min(100, score))

def _record_check(db, sid, ok, stage, lat, code=0, err_kind="", err_msg=""):
    db.exec("INSERT INTO checks(sourceId,ts,mode,ok,stage,lat,httpCode,errKind,errMsg) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, int(time.time() * 1000), "fast", 1 if ok else 0, stage, int(lat), code, err_kind, err_msg[:500]))

def _save_health(db, sid, stages, lat, err_kind="", err_msg="", health_threshold=30):
    now = int(time.time() * 1000)
    ok = bool(stages.get("home"))
    health = health_score(stages, lat)
    # consecFail = 连续体检不合格次数：四段全挂或健康分低于阈值记一次，合格清零
    qualified = health >= health_threshold and any(stages.get(k) for k in ("home", "cat", "detail", "player"))
    db.exec(
        "UPDATE sources SET health=?,avgLat=?,p95Lat=?,linkHome=?,linkCat=?,linkDetail=?,linkPlayer=?,"
        "lastOk=?,lastCheck=?,lastErrKind=?,lastErrMsg=?,consecFail=CASE WHEN ? THEN 0 ELSE consecFail+1 END WHERE id=?",
        (health, int(lat), int(lat),
         1 if stages.get("home") else 0, 1 if stages.get("cat") else 0,
         1 if stages.get("detail") else 0, 1 if stages.get("player") else 0,
         1 if ok else 0, now, err_kind, err_msg[:500], 1 if qualified else 0, sid))

def check_source(db, src, data_dir, timeout=30, health_threshold=30):
    sid, stages, start = src["id"], {}, time.time()
    err_kind = err_msg = ""
    try:
        if src["kind"] == "cms":
            home, code = cms_fetch(src["api"], {"ac": "list"}, timeout=timeout)
            stages["home"] = True
            _record_check(db, sid, True, "home", (time.time() - start) * 1000, code)
            items = home["items"]
            if home["classes"]:
                cat, _ = cms_fetch(src["api"], {"ac": "list", "t": home["classes"][0]["id"], "pg": 1}, timeout=timeout)
                stages["cat"] = True
                items = cat["items"] or items
            else:
                stages["cat"] = bool(items)
            if items and items[0].get("srcVodId"):
                det, _ = cms_fetch(src["api"], {"ac": "detail", "ids": items[0]["srcVodId"]}, timeout=timeout)
                stages["detail"] = bool(det["items"])
                stages["player"] = bool(det["items"] and det["items"][0].get("playUrl"))
            else:
                stages["detail"] = stages["player"] = False
            db.exec("UPDATE sources SET estTotal=? WHERE id=?", (home.get("total") or -1, sid))
        else:
            path = download_spider(src["api"], data_dir, timeout=timeout)
            out = run_spider(path, src.get("ext") or "", "check", timeout=max(60, timeout * 2))
            last = out[-1] if out else {}
            if not last.get("ok"):
                raise RuntimeError(last.get("errMsg") or "蜘蛛体检失败")
            stages = last.get("stages") or {}
            _record_check(db, sid, True, "home", (time.time() - start) * 1000)
    except Exception as e:
        err_kind, err_msg = type(e).__name__, str(e)
        _record_check(db, sid, False, "home", (time.time() - start) * 1000, 0, err_kind, err_msg)
    lat = (time.time() - start) * 1000
    _save_health(db, sid, stages, lat, err_kind, err_msg, health_threshold=health_threshold)
    return {"id": sid, "stages": stages, "health": health_score(stages, lat),
            "lat": int(lat), "errKind": err_kind, "errMsg": err_msg}

def fetch_source_classes(src, data_dir, timeout=30):
    """拉单个源的分类列表 [{id,name,cat}]。失败抛异常，由调用方标记。"""
    if src["kind"] == "cms":
        home, _ = cms_fetch(src["api"], {"ac": "list"}, timeout=timeout)
        classes = home["classes"]
    else:
        path = download_spider(src["api"], data_dir, timeout=timeout)
        out = run_spider(path, src.get("ext") or "", "classes", timeout=max(60, timeout * 2))
        last = out[-1] if out else {}
        if not last.get("ok"):
            raise RuntimeError(last.get("errMsg") or "蜘蛛分类拉取失败")
        classes = last.get("classes") or []
    result, seen = [], set()
    for c in classes:
        cid, name = str(c.get("id") or ""), str(c.get("name") or "").strip()
        if not name or (cid, name) in seen:
            continue
        seen.add((cid, name))
        result.append({"id": cid, "name": name, "cat": map_cat(name)})
    return result

def list_collect_categories(db, data_dir, ids=None, timeout=30):
    """汇总启用源（或指定源）的可选分类，按九分类码归组。
    返回 {groups:[{cat,name,source_count,raw:[{name,source_count}],
    entries:[{sourceId,sourceName,kind,classId,className,cat}]}],
    failed:[{id,name,kind,error}], sources:参与源数}。"""
    if ids:
        srcs = [db.one("SELECT * FROM sources WHERE id=?", (i,)) for i in ids]
        srcs = [s for s in srcs if s]
    else:
        srcs = db.q("SELECT * FROM sources WHERE enabled=1 ORDER BY health DESC")
    groups = {cat: {"cat": cat, "name": CAT_NAMES[cat], "entries": [],
                    "_sources": set(), "_raw": {}} for cat in CAT_ORDER}
    failed = []
    sources_without_4k = []
    for src in srcs:
        try:
            classes = fetch_source_classes(src, data_dir, timeout=timeout)
        except Exception as e:
            failed.append({"id": src["id"], "name": src["name"], "kind": src["kind"],
                           "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        if not classes:
            failed.append({"id": src["id"], "name": src["name"], "kind": src["kind"],
                           "error": "未返回任何分类"})
            continue
        if not any(is_4k_category(c["name"]) for c in classes):
            sources_without_4k.append({"id": src["id"], "name": src["name"],
                                       "kind": src["kind"]})
        for c in classes:
            g = groups[c["cat"]]
            g["entries"].append({"sourceId": src["id"], "sourceName": src["name"],
                                 "kind": src["kind"], "classId": c["id"],
                                 "className": c["name"], "cat": c["cat"],
                                 "is4k": is_4k_category(c["name"])})
            g["_sources"].add(src["id"])
            g["_raw"].setdefault(c["name"], set()).add(src["id"])
    out_groups = []
    for cat in CAT_ORDER:
        g = groups[cat]
        if not g["entries"]:
            continue
        out_groups.append({
            "cat": cat, "name": g["name"], "source_count": len(g["_sources"]),
            "raw": [{"name": n, "source_count": len(s)}
                    for n, s in sorted(g["_raw"].items(), key=lambda kv: -len(kv[1]))],
            "entries": g["entries"],
        })
    fourk_entries = sum(1 for g in out_groups for e in g["entries"] if e["is4k"])
    return {"groups": out_groups, "failed": failed, "sources": len(srcs),
            "fourk_entries": fourk_entries,
            "sources_without_4k": sources_without_4k}

def collect_source(db, src, data_dir, pages=3, progress=None, cancel=None, timeout=30,
                   selection=None, cat_stats=None, only_4k=False, collect_stats=None):
    """selection=None 采全部；否则只采 selection=[{id,name,cat,pages}] 勾选分类。
    cat_stats 可选 dict，按分类码累计入库条数。
    only_4k=True 只留疑似4K条目（标题/备注/typeName 含关键词），跳过数记 collect_stats。
    返回入库条数。"""
    sid, added, skipped_4k = src["id"], 0, 0
    def report(msg):
        if progress:
            progress(f"{src['name']}: {msg}")
    def bump(cat, n=1):
        if cat_stats is not None:
            cat_stats[cat] = cat_stats.get(cat, 0) + n
    if src["kind"] == "cms":
        if selection is not None:
            classes = [{"id": str(s.get("id") or ""), "name": s.get("name") or "",
                        "cat": s.get("cat") or map_cat(s.get("name") or ""),
                        "pages": max(1, int(s.get("pages") or pages))} for s in selection]
        else:
            home, _ = cms_fetch(src["api"], {"ac": "list"}, timeout=timeout)
            classes = [{"id": c["id"], "name": c["name"], "cat": map_cat(c["name"]),
                        "pages": pages} for c in home["classes"]] or \
                      [{"id": "", "name": "", "cat": "other", "pages": pages}]
        for c in classes:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("已取消")
            cat_added = 0
            for pg in range(1, c["pages"] + 1):
                params = {"ac": "list", "pg": pg}
                if c["id"]:
                    params["t"] = c["id"]
                data, _ = cms_fetch(src["api"], params, timeout=timeout)
                for it in data["items"]:
                    if not it.get("typeName"):
                        it["typeName"] = c["name"]
                    if only_4k and not is_suspect_4k(it):
                        skipped_4k += 1
                        continue
                    if db.upsert_video(sid, it):
                        added += 1; cat_added += 1
                report(f"分类 {CAT_NAMES[c['cat']]}({c['name'] or '全部'}) 第{pg}页 "
                       f"+{len(data['items'])}，累计{added}")
                if not data["items"] or pg >= data["pagecount"]:
                    break
            bump(c["cat"], cat_added)
            report(f"分类 {CAT_NAMES[c['cat']]}({c['name'] or '全部'}) 完成，入库 {cat_added} 条")
    else:
        path = download_spider(src["api"], data_dir, timeout=timeout)
        selected_cats = None
        arg = {"pages": pages}
        if selection is not None:
            selected_cats = {s.get("cat") or map_cat(s.get("name") or "") for s in selection}
            arg["selected"] = [{"id": str(s.get("id") or ""), "name": s.get("name") or "",
                                "pages": max(1, int(s.get("pages") or pages))} for s in selection]
        def on_line(obj):
            nonlocal added, skipped_4k
            if obj.get("type") == "item":
                type_name = obj.get("typeName") or ""
                cat = map_cat(type_name)
                # 选分类时首页推荐只收勾选分类，未勾选零入库
                if selected_cats is not None and obj.get("home") and cat not in selected_cats:
                    return
                it = _vod_item(obj.get("item") or {}, type_name)
                if only_4k and not is_suspect_4k(it):
                    skipped_4k += 1
                    return
                if db.upsert_video(sid, it):
                    added += 1; bump(cat)
            elif obj.get("type") == "progress":
                tname = obj.get("typeName") or ""
                report(f"分类 {CAT_NAMES[map_cat(tname)]}({tname}) 第{obj.get('page')}页 "
                       f"+{obj.get('count')}，累计{added}")
            elif obj.get("type") == "cat_error":
                report(f"分类 {obj.get('typeName')} 失败: {obj.get('errMsg')}")
        max_pages = max([pages] + [int(s.get("pages") or pages) for s in (selection or [])])
        out = run_spider(path, src.get("ext") or "", "collect", arg,
                         timeout=max(300, max_pages * 120), on_line=on_line, cancel=cancel)
        last = out[-1] if out else {}
        if last.get("ok") is False:
            raise RuntimeError(last.get("errMsg") or "蜘蛛采集失败")
    if collect_stats is not None:
        collect_stats["skipped_4k"] = collect_stats.get("skipped_4k", 0) + skipped_4k
    report(f"完成，入库 {added} 条" + (f"，只留疑似4K过滤跳过 {skipped_4k} 条" if only_4k else ""))
    return added

# ---------------- 4K 分辨率验真 ----------------
def parse_play_urls(play_url):
    """CMS vod_play_url（线路$$$分隔、集#分隔、集名$地址）提取每条线路首集地址。"""
    urls = []
    for group in str(play_url or "").split("$$$"):
        eps = [e for e in group.split("#") if e.strip()]
        if not eps:
            continue
        first = eps[0].strip()
        url = first.split("$", 1)[1] if "$" in first else first
        if url.startswith(("http://", "https://")):
            urls.append(url)
    return urls

def parse_m3u8_resolution(text):
    """解析 m3u8 master playlist 的 RESOLUTION，返回最大 (宽,高)，无则 (0,0)。"""
    best = (0, 0)
    for m in re.finditer(r"RESOLUTION\s*=\s*(\d+)\s*x\s*(\d+)", text or "", re.I):
        w, h = int(m.group(1)), int(m.group(2))
        if w > best[0]:
            best = (w, h)
    return best

def ffprobe_resolution(url, timeout=15):
    """环境有 ffprobe 时探测分辨率；无 ffprobe 或失败返回 (0,0)。"""
    exe = shutil.which("ffprobe")
    if not exe:
        return 0, 0
    check_url_allowed(url)
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-protocol_whitelist", "http,https,tcp,tls,crypto",
             "-select_streams", "v:0", "-show_entries", "stream=width,height",
             "-of", "json", url],
            capture_output=True, text=True, timeout=timeout)
        streams = (json.loads(out.stdout or "{}").get("streams") or [])
        if streams:
            return int(streams[0].get("width") or 0), int(streams[0].get("height") or 0)
    except Exception:
        pass
    return 0, 0

def probe_url_resolution(url, timeout=10, use_ffprobe=True):
    """先拉 m3u8 解析 RESOLUTION，解析不到再 ffprobe。返回 (宽,高)。"""
    check_url_allowed(url)
    try:
        text, _ = fetch_text(url, timeout=timeout, max_bytes=1024 * 1024)
        w, h = parse_m3u8_resolution(text)
        if w:
            return w, h
        if "#EXTM3U" not in text and not use_ffprobe:
            return 0, 0
    except Exception:
        pass
    if use_ffprobe:
        return ffprobe_resolution(url, timeout=max(5, timeout + 5))
    return 0, 0

def fetch_play_urls(db, rel, data_dir, timeout=30):
    """回源取一条 video_sources 关系的播放地址列表（CMS detail / py 沙盒 detail）。"""
    src = db.one("SELECT * FROM sources WHERE id=?", (rel["sourceId"],))
    if not src or not rel.get("srcVodId"):
        return []
    if src["kind"] == "cms":
        det, _ = cms_fetch(src["api"], {"ac": "detail", "ids": rel["srcVodId"]},
                           timeout=timeout)
        urls = []
        for it in det["items"]:
            urls += parse_play_urls(it.get("playUrl"))
        return urls
    path = download_spider(src["api"], data_dir, timeout=timeout)
    out = run_spider(path, src.get("ext") or "", "detail",
                     {"id": rel["srcVodId"]}, timeout=max(60, timeout * 2))
    last = out[-1] if out else {}
    if not last.get("ok"):
        raise RuntimeError(last.get("errMsg") or "蜘蛛详情拉取失败")
    return [u for u in (last.get("urls") or [])
            if str(u).startswith(("http://", "https://"))]

def verify_one_4k(db, rel, data_dir, timeout=30, probe=None):
    """验真一条关系：任一线路宽≥3840 判真4K；全部候选都测出分辨率且都<3840 判假4K；
    其余（取不到地址/测不出/部分未知）判未知，不删。结果落 verify_results。"""
    probe = probe or (lambda u: probe_url_resolution(u, timeout=10))
    status, width, height, play_url, reason = "unknown", 0, 0, "", ""
    try:
        urls = fetch_play_urls(db, rel, data_dir, timeout=timeout)[:3]
        if not urls:
            reason = "回源未取到播放地址"
        else:
            known, unknown = [], 0
            for u in urls:
                try:
                    w, h = probe(u)
                except Exception:
                    w, h = 0, 0
                if w:
                    known.append((w, h, u))
                else:
                    unknown += 1
            if known:
                width, height, play_url = max(known)
                if width >= 3840:
                    status, reason = "true", f"实测 {width}x{height}"
                elif unknown == 0:
                    status, reason = "fake", f"实测最高 {width}x{height}，低于4K"
                else:
                    reason = f"已知最高 {width}x{height}，另有{unknown}条线路测不出"
            else:
                play_url = urls[0]
                reason = "播放地址测不出分辨率"
                if not shutil.which("ffprobe"):
                    reason += "（环境无 ffprobe）"
    except Exception as e:
        reason = f"{type(e).__name__}: {e}"[:300]
    db.exec(
        "INSERT INTO verify_results(videoSourceId,vid,sourceId,status,width,height,playUrl,reason,checkedAt)"
        " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(videoSourceId) DO UPDATE SET"
        " vid=excluded.vid,sourceId=excluded.sourceId,status=excluded.status,width=excluded.width,"
        " height=excluded.height,playUrl=excluded.playUrl,reason=excluded.reason,checkedAt=excluded.checkedAt",
        (rel["id"], rel["vid"], rel["sourceId"], status, width, height,
         play_url, reason, int(time.time() * 1000)))
    return {"id": rel["id"], "vid": rel["vid"], "status": status,
            "width": width, "height": height, "reason": reason}

def suspect_4k_relations(db, source_ids=None):
    rows = db.q(
        "SELECT vs.*,v.title AS vtitle,v.remarks AS vremarks,v.typeName AS vtypeName,"
        " s.name AS sourceName FROM video_sources vs"
        " JOIN videos v ON v.vid=vs.vid JOIN sources s ON s.id=vs.sourceId"
        " ORDER BY vs.id")
    if source_ids:
        wanted = {int(i) for i in source_ids}
        rows = [r for r in rows if r["sourceId"] in wanted]
    return [r for r in rows if is_suspect_4k(
        {"title": r["vtitle"], "remarks": r["vremarks"] or r["remarks"],
         "typeName": r["vtypeName"]})]

def verify_4k(db, data_dir, source_ids=None, progress=None, cancel=None,
              timeout=30, concurrency=4, probe=None):
    """对疑似4K条目批量验真，限并发。返回 {total,true,fake,unknown}。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    rels = suspect_4k_relations(db, source_ids)
    counts = {"total": len(rels), "true": 0, "fake": 0, "unknown": 0}
    if progress:
        progress(f"4K验真：疑似4K条目 {len(rels)} 条，并发 {max(1, min(8, concurrency))}")
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(8, concurrency))) as pool:
        futs = {pool.submit(verify_one_4k, db, r, data_dir, timeout, probe): r
                for r in rels}
        for fut in as_completed(futs):
            if cancel is not None and cancel.is_set():
                for f in futs:
                    f.cancel()
                raise InterruptedError("已取消")
            rel = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"status": "unknown", "reason": f"{type(e).__name__}: {e}"}
            counts[r["status"]] = counts.get(r["status"], 0) + 1
            done += 1
            if progress:
                progress(f"验真 {done}/{len(rels)} {rel['vtitle']}（{rel['sourceName']}）"
                         f" -> {r['status']} {r.get('reason') or ''}")
    if progress:
        progress(f"4K验真完成：真4K {counts['true']}，假4K {counts['fake']}，未知 {counts['unknown']}")
    return counts

def delete_fake_4k(db, preview=False):
    """删除假4K关系条目；独占片目随之删除，共享片目保留重算。未知/真4K不动。"""
    rows = db.q("SELECT vs.id,vs.vid,v.title FROM verify_results vr"
                " JOIN video_sources vs ON vs.id=vr.videoSourceId"
                " JOIN videos v ON v.vid=vs.vid WHERE vr.status='fake'")
    vids = sorted({r["vid"] for r in rows})
    orphan = 0
    for vid in vids:
        total = db.one("SELECT COUNT(*) n FROM video_sources WHERE vid=?", (vid,))["n"]
        fake = sum(1 for r in rows if r["vid"] == vid)
        if total <= fake:
            orphan += 1
    result = {"fake_entries": len(rows), "videos": len(vids),
              "orphan_videos": orphan, "titles": [r["title"] for r in rows[:30]]}
    if preview or not rows:
        return result
    now = int(time.time() * 1000)
    with db.lock:
        db.con.execute("DELETE FROM video_sources WHERE id IN"
                       " (SELECT videoSourceId FROM verify_results WHERE status='fake')")
        db.con.execute("DELETE FROM verify_results WHERE status='fake'")
        db.con.execute("DELETE FROM verify_results WHERE videoSourceId NOT IN"
                       " (SELECT id FROM video_sources)")
        db.con.execute("DELETE FROM videos WHERE vid NOT IN (SELECT vid FROM video_sources)")
        for vid in vids:
            db.con.execute(
                "UPDATE videos SET srcCount=(SELECT COUNT(DISTINCT sourceId) FROM video_sources WHERE vid=?) WHERE vid=?",
                (vid, vid))
        db.con.execute(
            "INSERT INTO delete_log(ts,method,reason,sourceName,sourceApi,exclusive,shared)"
            " VALUES(?,?,?,?,?,?,?)",
            (now, "fake4k", f"删除假4K条目 {len(rows)} 条", "", "", orphan,
             len(vids) - orphan))
        db.con.commit()
    result["deleted"] = len(rows)
    return result

# ---------------- 快照导出/导入 ----------------
def export_snapshot(db, out_gz_path):
    tmp = tempfile.mkdtemp(prefix="poolweb-export-")
    try:
        snap = os.path.join(tmp, "fnstream_source_pool.db")
        with db.lock:
            dest = sqlite3.connect(snap)
            db.con.backup(dest)
            dest.close()
        con = sqlite3.connect(snap)
        con.executescript(SCHEMA)
        con.execute("DROP TABLE IF EXISTS import_registry")
        con.execute("DROP TABLE IF EXISTS poolweb_settings")
        con.execute("DROP TABLE IF EXISTS delete_log")
        con.execute("DROP TABLE IF EXISTS verify_results")
        con.execute("DELETE FROM checks")
        con.execute("UPDATE video_sources SET detail='',detailAt=0,vodTime=''")
        con.execute("UPDATE videos SET vodTime=''")
        counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("sources", "videos", "video_sources")}
        meta = {"snapshot_version": "1", "exported_at": str(int(time.time() * 1000)),
                "sources": str(counts["sources"]), "videos": str(counts["videos"]),
                "video_sources": str(counts["video_sources"]), "generator": "PoolWeb"}
        for k, v in meta.items():
            con.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
        if not con.execute("SELECT 1 FROM android_metadata").fetchone():
            con.execute("INSERT INTO android_metadata(locale) VALUES('en_US')")
        con.commit()
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"导出完整性校验失败: {integrity}")
        con.execute("VACUUM")
        con.commit(); con.close()
        with open(snap, "rb") as f_in, gzip.open(out_gz_path, "wb", compresslevel=9) as f_out:
            shutil.copyfileobj(f_in, f_out)
        return counts
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def import_snapshot(db, gz_bytes, filename=""):
    if len(gz_bytes) > MAX_SNAPSHOT_BYTES:
        raise ValueError("快照过大")
    raw = gzip.decompress(gz_bytes) if gz_bytes[:2] == b"\x1f\x8b" else gz_bytes
    if raw[:16] != b"SQLite format 3\x00":
        raise ValueError("不是有效的 SQLite 快照")
    tmp = tempfile.mkdtemp(prefix="poolweb-import-")
    try:
        path = os.path.join(tmp, "snap.db")
        with open(path, "wb") as f:
            f.write(raw)
        src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"sources", "videos", "video_sources"} <= tables:
            raise ValueError("快照缺少 sources/videos/video_sources 表")
        snap_counts = {t: src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                       for t in ("sources", "videos", "video_sources")}
        before = db.stats()
        # 源按 api+name 合并，片库按 vid 合并，关系按新源 id 重映射
        id_map = {}
        sources_added = 0
        for r in src.execute("SELECT * FROM sources"):
            d = dict(r)
            sid, added = db.add_source(d.get("name") or "", d.get("api") or "", d.get("kind") or "py",
                                   d.get("ext") or "", d.get("origin") or "", d.get("playerUrl") or "")
            sources_added += 1 if added else 0
            id_map[d["id"]] = sid
            db.exec("UPDATE sources SET health=?,enabled=? WHERE id=?",
                    (d.get("health") or 0, d.get("enabled", 1), sid))
        now = int(time.time() * 1000)
        for r in src.execute("SELECT * FROM videos"):
            d = dict(r)
            db.exec("INSERT OR IGNORE INTO videos(vid,title,normTitle,year,pic,cat,typeName,remarks,srcCount,lastSeen,firstSeen)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (d["vid"], d.get("title") or "", d.get("normTitle") or norm_title(d.get("title") or ""),
                     d.get("year") or "", d.get("pic") or "", d.get("cat") or "other",
                     d.get("typeName") or "", d.get("remarks") or "", d.get("srcCount") or 0,
                     d.get("lastSeen") or now, d.get("firstSeen") or now))
        n = 0
        for r in src.execute("SELECT * FROM video_sources"):
            d = dict(r)
            if d.get("sourceId") not in id_map:
                continue
            exist = db.one("SELECT id FROM video_sources WHERE sourceId=? AND vid=?", (id_map[d["sourceId"]], d["vid"]))
            if not exist:
                db.exec("INSERT INTO video_sources(vid,sourceId,srcVodId,pic,remarks,lastSeen) VALUES(?,?,?,?,?,?)",
                        (d["vid"], id_map[d["sourceId"]], d.get("srcVodId") or "",
                         d.get("pic") or "", d.get("remarks") or "", d.get("lastSeen") or now))
                n += 1
        src.close()
        after = db.stats()
        base_name = os.path.basename(str(filename or ""))
        legacy = bool(base_name) and base_name != SNAPSHOT_FILENAME and base_name.endswith("_source_pool.db.gz")
        return {"format": "源池快照", "filename": base_name or SNAPSHOT_FILENAME,
                "legacy_name": legacy,
                "name_note": ("旧名快照已兼容导入，新导出名为 " + SNAPSHOT_FILENAME) if legacy else "",
                "sources": snap_counts["sources"], "sources_added": sources_added,
                "duplicate_sources": snap_counts["sources"] - sources_added,
                "videos": snap_counts["videos"],
                "videos_added": after["videos"] - before["videos"],
                "video_sources": snap_counts["video_sources"],
                "video_sources_added": n,
                "video_sources_skipped": snap_counts["video_sources"] - n,
                "library_before": {k: before[k] for k in ("sources", "videos", "video_sources")},
                "library_after": {k: after[k] for k in ("sources", "videos", "video_sources")}}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 订阅格式自动识别 ----------------
def classify_url(url):
    u = str(url or "").strip()
    low = u.lower().split("?")[0]
    if low.endswith(".py"):
        return "py"
    if low.endswith((".m3u", ".m3u8")) or "/live" in low and low.endswith(".txt"):
        return "live"
    if "provide/vod" in low or "api.php" in low or low.endswith("/vod") or "ac=list" in u.lower():
        return "cms"
    if u.startswith("csp_"):
        return "jar"
    return "unknown"

def _reg(name, api, kind, status, reason, origin):
    return {"name": name or api, "api": api, "kind": kind, "status": status,
            "reason": reason, "origin": origin}

def _src(name, api, kind, ext, origin, player_url=""):
    return {"name": name or api, "api": api, "kind": kind, "ext": ext or "",
            "origin": origin, "playerUrl": player_url or ""}

def _extract_idj(obj, origin, sources, registry, depth=0):
    """idj 插件订阅：递归找带 api/url 的条目，提取 CMS/py 源。"""
    if depth > 6:
        return
    if isinstance(obj, list):
        for it in obj:
            _extract_idj(it, origin, sources, registry, depth + 1)
        return
    if not isinstance(obj, dict):
        return
    api = str(obj.get("api") or obj.get("url") or obj.get("source") or "").strip()
    name = str(obj.get("name") or obj.get("title") or obj.get("key") or api)
    typ = str(obj.get("type") or obj.get("kind") or "").lower()
    if api and (api.startswith("http") or api.startswith("csp_")):
        kind = classify_url(api)
        if typ in ("cms", "py", "live"):
            kind = typ
        ext = obj.get("ext") or obj.get("config") or ""
        if not isinstance(ext, str):
            ext = json.dumps(ext, ensure_ascii=False)
        if kind in ("cms", "py"):
            sources.append(_src(name, api, kind, ext, origin))
            return
        if kind == "live":
            registry.append(_reg(name, api, "live", "registered", "直播源只登记，不进片库采集", origin))
            return
        if kind == "jar":
            registry.append(_reg(name, api, "jar", "unsupported", "JAR/csp_ 蜘蛛不支持采集", origin))
            return
        # unknown http 条目继续递归其子字段（可能是 manifest 容器）
    for v in obj.values():
        if isinstance(v, (dict, list)):
            _extract_idj(v, origin, sources, registry, depth + 1)

def tolerant_json_loads(raw):
    """容错解析 TVBox 配置：# 注释行、// 与 /* */ 注释、尾逗号、非法转义(\' 等)。"""
    try:
        return json.loads(raw)
    except Exception:
        pass
    cleaned = "\n".join(ln for ln in raw.splitlines()
                          if not ln.strip().startswith("#"))
    cleaned = re.sub(r"(?m)^\s*//.*$", "", cleaned)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.S)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    # 非法转义成对扫描：\\? 等合法转义不动，\' \? 等非法转义去掉反斜杠
    def _fix_escape(m):
        c = m.group(1)
        if c == "u":
            return m.group(0) if re.fullmatch(r"[0-9a-fA-F]{4}", m.group(2) or "") else "u"
        return m.group(0) if c in '"\\/bfnrt' else c
    cleaned = re.sub(r"\\(u)([0-9a-fA-F]{0,4})|\\(.)",
                     lambda m: _fix_escape(m) if m.group(1) else
                     (m.group(0) if m.group(3) in '"\\/bfnrt' else m.group(3)), cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        return None

def parse_any_format(text, origin=""):
    """自动识别订阅格式。返回 {format, sources, registry, warehouses, counts}。
    sources 可采集(cms/py)，registry 为登记不采集(live/jar/unknown)，不静默丢弃。"""
    raw = (text or "").strip()
    result = {"format": "unknown", "sources": [], "registry": [], "warehouses": []}
    if not raw:
        return result
    # base64 编码配置
    if re.fullmatch(r"[A-Za-z0-9+/=\s]{40,}", raw) and not raw.startswith("{"):
        try:
            decoded = base64.b64decode(raw).decode("utf-8")
            if decoded.strip().startswith(("{", "[")):
                inner = parse_any_format(decoded, origin)
                inner["format"] = "base64+" + inner["format"]
                return inner
        except Exception:
            pass
    # m3u 直播订阅内容
    if raw.startswith("#EXTM3U") or "#EXTINF" in raw[:2000]:
        n = raw.count("#EXTINF")
        result["format"] = "m3u直播订阅"
        result["registry"].append(_reg(origin or "m3u直播订阅", origin, "live", "registered",
                                        f"直播订阅只登记（{n} 个频道），不进片库采集", origin))
        result["counts"] = {"live": 1}
        return result
    # JSON 类（容错：#注释/非法转义/尾逗号，真实 TVBox 配置常见）
    data = tolerant_json_loads(raw)
    if data is not None:
        if isinstance(data, dict) and (isinstance(data.get("sites"), list)
                                       or isinstance(data.get("urls"), list)):
            result["format"] = "TVBox配置"
            for site in data.get("sites") or []:
                if not isinstance(site, dict):
                    continue
                api = str(site.get("api") or "").strip()
                name = str(site.get("name") or site.get("key") or api)
                if not api:
                    result["registry"].append(_reg(name, "", "unknown", "unsupported", "站点缺少 api", origin))
                    continue
                if api.startswith("csp_"):
                    result["registry"].append(_reg(name, api, "jar", "unsupported", "JAR/csp_ 蜘蛛不支持采集", origin))
                    continue
                if api.startswith(("./", "../")) and str(origin).startswith("http"):
                    api = urllib.parse.urljoin(origin, api)
                ext = site.get("ext") or ""
                if not isinstance(ext, str):
                    ext = json.dumps(ext, ensure_ascii=False)
                kind = guess_kind(api, site.get("type"))
                result["sources"].append(_src(name, api, kind, ext, origin, str(site.get("playerUrl") or site.get("playUrl") or site.get("play_url") or "")))
            for live in data.get("lives") or []:
                if isinstance(live, dict):
                    result["registry"].append(_reg(str(live.get("name") or "直播"), str(live.get("url") or ""),
                                                    "live", "registered", "直播源只登记，不进片库采集", origin))
            for wh in data.get("urls") or []:
                if isinstance(wh, dict) and wh.get("url"):
                    result["warehouses"].append({"name": str(wh.get("name") or ""), "url": str(wh["url"])})
                elif isinstance(wh, str):
                    result["warehouses"].append({"name": "", "url": wh})
            if result["warehouses"] and not result["sources"]:
                result["format"] = "TVBox多仓"
        elif isinstance(data, list) and data and all(isinstance(x, (str, dict)) for x in data):
            # JSON 数组：CMS/py 列表或 idj 条目
            result["format"] = "JSON源列表/idj订阅"
            _extract_idj(data, origin, result["sources"], result["registry"])
        elif isinstance(data, dict):
            result["format"] = "idj插件订阅"
            _extract_idj(data, origin, result["sources"], result["registry"])
        counts = {}
        for x in result["sources"]:
            counts[x["kind"]] = counts.get(x["kind"], 0) + 1
        for x in result["registry"]:
            counts[x["kind"]] = counts.get(x["kind"], 0) + 1
        if result["warehouses"]:
            counts["warehouse"] = len(result["warehouses"])
        result["counts"] = counts
        return result
    # txt 列表 / 单个地址：每行 名称,地址 或 名称 地址 或纯地址
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if lines:
        result["format"] = "txt源列表" if len(lines) > 1 else "单个源地址"
        for ln in lines:
            m = re.search(r"(https?://\S+|csp_\S+)", ln)
            if not m:
                result["registry"].append(_reg(ln[:60], "", "unknown", "unsupported", "未识别出地址", origin))
                continue
            api = m.group(1).rstrip(",")
            name = ln[:m.start()].strip(" ,，\t") or api
            kind = classify_url(api)
            if kind in ("cms", "py"):
                result["sources"].append(_src(name, api, kind, "", origin))
            elif kind == "live":
                result["registry"].append(_reg(name, api, "live", "registered", "直播源只登记，不进片库采集", origin))
            elif kind == "jar":
                result["registry"].append(_reg(name, api, "jar", "unsupported", "JAR/csp_ 蜘蛛不支持采集", origin))
            else:
                # 未知 http 地址按 CMS 候选登记并标记，体检时验证
                result["sources"].append(_src(name, api, "cms", "", origin))
                result["registry"].append(_reg(name, api, "unknown", "candidate",
                                                "地址形态未识别，暂按 CMS 候选导入，体检验证", origin))
        counts = {}
        for x in result["sources"]:
            counts[x["kind"]] = counts.get(x["kind"], 0) + 1
        for x in result["registry"]:
            counts[x["kind"]] = counts.get(x["kind"], 0) + 1
        result["counts"] = counts
    return result

def import_parsed(db, parsed):
    before = db.stats()
    added = 0
    for src in parsed["sources"]:
        if db.add_source(src["name"], src["api"], src["kind"], src["ext"], src["origin"], src["playerUrl"])[1]:
            added += 1
    now = int(time.time() * 1000)
    for r in parsed["registry"]:
        exist = db.one("SELECT id FROM import_registry WHERE api=? AND name=? AND kind=?",
                       (r["api"], r["name"], r["kind"]))
        if not exist:
            db.exec("INSERT INTO import_registry(name,api,kind,status,reason,origin,createdAt) VALUES(?,?,?,?,?,?,?)",
                    (r["name"], r["api"], r["kind"], r["status"], r["reason"], r["origin"], now))
    after = db.stats()
    reasons = {}
    for r in parsed["registry"]:
        reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    return {"format": parsed["format"], "counts": parsed.get("counts") or {},
            "added": added, "sources": len(parsed["sources"]),
            "duplicate_sources": len(parsed["sources"]) - added,
            "registered": len(parsed["registry"]), "registry_reasons": reasons,
            "registry": parsed["registry"][:50],
            "library_before": {k: before[k] for k in ("sources", "videos", "video_sources")},
            "library_after": {k: after[k] for k in ("sources", "videos", "video_sources")},
            "videos_delta": after["videos"] - before["videos"]}

# ---------------- 1.0.0-rebuild 新增：自动删不合格/选中删除/清理重置/多 py 上传 ----------------
SETTINGS_DEFAULTS = {"auto_delete": "1", "health_threshold": "30", "consec_threshold": "3"}

def get_settings(db):
    s = dict(SETTINGS_DEFAULTS)
    for r in db.q("SELECT k,v FROM poolweb_settings"):
        if r["k"] in s:
            s[r["k"]] = r["v"]
    return {"auto_delete": s["auto_delete"] == "1",
            "health_threshold": max(0, min(100, int(s["health_threshold"] or 30))),
            "consec_threshold": max(1, min(20, int(s["consec_threshold"] or 3)))}

def save_settings(db, body):
    cur = get_settings(db)
    vals = {
        "auto_delete": "1" if body.get("auto_delete", cur["auto_delete"]) else "0",
        "health_threshold": str(max(0, min(100, int(body.get("health_threshold", cur["health_threshold"]))))),
        "consec_threshold": str(max(1, min(20, int(body.get("consec_threshold", cur["consec_threshold"]))))),
    }
    for k, v in vals.items():
        db.exec("INSERT INTO poolweb_settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
    return get_settings(db)

def source_unqualified(src, health_threshold=30):
    """已体检且不合格：四段全挂或健康分低于阈值。未体检不算。"""
    if not src or not src.get("lastCheck"):
        return False
    all_fail = not any(src.get(k) for k in ("linkHome", "linkCat", "linkDetail", "linkPlayer"))
    return all_fail or (src.get("health") or 0) < health_threshold

def delete_preview(db, ids):
    ids = [int(i) for i in (ids or [])]
    srcs = [db.one("SELECT * FROM sources WHERE id=?", (i,)) for i in ids]
    srcs = [s for s in srcs if s]
    real_ids = [s["id"] for s in srcs]
    exclusive = shared = 0
    if real_ids:
        ph = ",".join("?" * len(real_ids))
        exclusive = db.one(
            f"SELECT COUNT(*) n FROM videos WHERE vid IN (SELECT vid FROM video_sources WHERE sourceId IN ({ph}))"
            f" AND vid NOT IN (SELECT vid FROM video_sources WHERE sourceId NOT IN ({ph}))",
            real_ids + real_ids)["n"]
        shared = db.one(
            f"SELECT COUNT(DISTINCT vid) n FROM video_sources WHERE sourceId IN ({ph})"
            f" AND vid IN (SELECT vid FROM video_sources WHERE sourceId NOT IN ({ph}))",
            real_ids + real_ids)["n"]
    return {"ids": real_ids, "names": [s["name"] for s in srcs],
            "count": len(srcs), "exclusive_videos": exclusive, "shared_videos": shared}

def delete_sources(db, ids, method="manual", reason="", data_dir=None):
    """共用删除：清关联关系与体检记录，独占片目删除、共享片目保留并重算 srcCount，写删除日志。"""
    preview = delete_preview(db, ids)
    real_ids = preview["ids"]
    if not real_ids:
        return {**preview, "deleted": 0}
    srcs = [db.one("SELECT * FROM sources WHERE id=?", (i,)) for i in real_ids]
    ph = ",".join("?" * len(real_ids))
    affected = [r["vid"] for r in db.q(
        f"SELECT DISTINCT vid FROM video_sources WHERE sourceId IN ({ph})", real_ids)]
    now = int(time.time() * 1000)
    with db.lock:
        db.con.execute(f"DELETE FROM verify_results WHERE sourceId IN ({ph})", real_ids)
        db.con.execute(f"DELETE FROM video_sources WHERE sourceId IN ({ph})", real_ids)
        db.con.execute(f"DELETE FROM checks WHERE sourceId IN ({ph})", real_ids)
        db.con.execute(f"DELETE FROM sources WHERE id IN ({ph})", real_ids)
        db.con.execute("DELETE FROM videos WHERE vid NOT IN (SELECT vid FROM video_sources)")
        for vid in affected:
            db.con.execute(
                "UPDATE videos SET srcCount=(SELECT COUNT(DISTINCT sourceId) FROM video_sources WHERE vid=?) WHERE vid=?",
                (vid, vid))
        for s in srcs:
            db.con.execute(
                "INSERT INTO delete_log(ts,method,reason,sourceName,sourceApi,exclusive,shared) VALUES(?,?,?,?,?,?,?)",
                (now, method, reason, s["name"], s["api"],
                 preview["exclusive_videos"], preview["shared_videos"]))
        db.con.commit()
    # 上传的 py 源删源连文件删（仅限 data/uploads/py 内）
    if data_dir:
        up_dir = os.path.abspath(os.path.join(data_dir, "uploads", "py"))
        for s in srcs:
            api = os.path.abspath(s["api"]) if s["api"] else ""
            if api.startswith(up_dir + os.sep) and os.path.isfile(api):
                try: os.remove(api)
                except OSError: pass
    return {**preview, "deleted": len(real_ids)}

def maybe_auto_delete(db, sid, settings=None, data_dir=None):
    """体检后自动删除不合格源：开关开、已体检不合格、连续不合格达阈值才删。"""
    settings = settings or get_settings(db)
    if not settings["auto_delete"]:
        return None
    src = db.one("SELECT * FROM sources WHERE id=?", (sid,))
    if not src or not source_unqualified(src, settings["health_threshold"]):
        return None
    if (src.get("consecFail") or 0) < settings["consec_threshold"]:
        return None
    reason = (f"体检不合格自动删除：健康{src['health']}低于阈值{settings['health_threshold']}"
              f"，连续不合格{src['consecFail']}次达阈值{settings['consec_threshold']}")
    result = delete_sources(db, [sid], method="auto", reason=reason, data_dir=data_dir)
    result["name"] = src["name"]; result["reason"] = reason
    return result

def sort_sources(rows, by="health", order="desc"):
    """源列表排序：默认健康分从高到低，未体检排最后；可按延迟/名称，升/降序。"""
    rev = order != "asc"
    if by == "name":
        return sorted(rows, key=lambda r: (str(r.get("name") or "")), reverse=rev)
    if by == "lat":
        checked = [r for r in rows if (r.get("avgLat") or -1) >= 0]
        unchecked = [r for r in rows if (r.get("avgLat") or -1) < 0]
        # 延迟升序=快在前（默认），降序=慢在前；无延迟数据排最后
        return sorted(checked, key=lambda r: r["avgLat"], reverse=rev) + unchecked
    checked = [r for r in rows if r.get("lastCheck")]
    unchecked = [r for r in rows if not r.get("lastCheck")]
    return sorted(checked, key=lambda r: (r.get("health") or 0), reverse=rev) + unchecked

def clean_scope_ids(db, scope, settings=None):
    settings = settings or get_settings(db)
    if scope == "all":
        rows = db.q("SELECT id FROM sources")
    elif scope == "invalid":
        rows = [r for r in db.q("SELECT * FROM sources")
                if source_unqualified(r, settings["health_threshold"])]
    elif scope == "unchecked":
        rows = db.q("SELECT id FROM sources WHERE lastCheck=0")
    elif scope == "disabled":
        rows = db.q("SELECT id FROM sources WHERE enabled=0")
    else:
        raise ValueError(f"未知清理范围: {scope}")
    return [r["id"] for r in rows]

def reset_all(db, data_dir):
    """重置清空：恢复最初安装状态。"""
    counts = db.stats()
    with db.lock:
        for t in ("verify_results", "video_sources", "checks", "videos", "sources",
                  "import_registry", "delete_log", "poolweb_settings", "meta"):
            db.con.execute(f"DELETE FROM {t}")
        db.con.commit()
    for sub in ("uploads", "spiders"):
        shutil.rmtree(os.path.join(data_dir, sub), ignore_errors=True)
    import glob as _glob
    for gz in _glob.glob(os.path.join(data_dir, "*_source_pool.db.gz")):
        try: os.remove(gz)
        except OSError: pass
    return {"reset": True, "cleared": counts, "settings": get_settings(db)}

def upload_py_files(db, data_dir, files):
    """多个 .py 文件批量上传登记：限大小、语法校验只编译不执行、同名自动改名、逐个报告。"""
    up_dir = os.path.join(data_dir, "uploads", "py")
    os.makedirs(up_dir, exist_ok=True)
    results = []
    for f in files or []:
        filename = os.path.basename(str(f.get("filename") or "spider.py"))
        try:
            if not filename.lower().endswith(".py"):
                raise ValueError("只接受 .py 文件")
            data = base64.b64decode(f.get("data") or "")
            if not data:
                raise ValueError("文件为空")
            if len(data) > MAX_SPIDER_BYTES:
                raise ValueError(f"文件过大（限 {MAX_SPIDER_BYTES // 1024 // 1024}MB）")
            text = data.decode("utf-8")  # 非 UTF-8 报错
            compile(text, filename, "exec")  # 只编译校验语法，不执行
            stem, ext = os.path.splitext(filename)
            path = os.path.join(up_dir, filename)
            n = 1
            while os.path.exists(path):
                n += 1
                path = os.path.join(up_dir, f"{stem}_{n}{ext}")
            with open(path, "wb") as fh:
                fh.write(data)
            name = os.path.splitext(os.path.basename(path))[0]
            sid, added = db.add_source(name, os.path.abspath(path), "py", "", "py文件上传")
            results.append({"filename": filename, "ok": True, "id": sid, "added": added,
                            "saved_as": os.path.basename(path), "name": name})
        except Exception as e:
            results.append({"filename": filename, "ok": False,
                            "error": f"{type(e).__name__}: {e}"})
    return {"results": results,
            "ok_count": sum(1 for r in results if r["ok"]),
            "fail_count": sum(1 for r in results if not r["ok"])}

# ---------------- 网页界面 ----------------
INDEX_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PoolWeb 源池</title>
<style>body{font-family:system-ui,sans-serif;margin:20px;background:#111;color:#eee}
input,textarea,select,button{margin:4px;padding:7px;border-radius:6px;border:1px solid #444;background:#222;color:#eee}
button{cursor:pointer;background:#2456a6}button:hover{background:#2f6fd0}
.card{background:#1a1a1a;border:1px solid #333;border-radius:10px;padding:14px;margin:12px 0}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #333;padding:6px;text-align:left;word-break:break-all}
img.poster{width:54px;height:76px;object-fit:cover;border-radius:4px;background:#333}
#log{white-space:pre-wrap;background:#000;padding:10px;border-radius:8px;max-height:260px;overflow:auto;font-size:12px}
.ok{color:#5d5}.bad{color:#f66}button:disabled{opacity:.55;cursor:wait}
#importStatus{display:none;border:1px solid #7a4a1e;border-radius:8px;padding:10px;margin:8px 0}
.impbar{height:10px;background:#333;border-radius:5px;overflow:hidden;margin-top:6px}
.impbar i{display:block;height:100%;width:35%;background:#2f6fd0;border-radius:5px;animation:impslide 1.1s infinite alternate}
@keyframes impslide{from{margin-left:0}to{margin-left:65%}}.grid{display:flex;flex-wrap:wrap;gap:10px}.grid .card{flex:1;min-width:280px}</style></head>
<body><h2>PoolWeb 源池工具</h2><div id="stats"></div>
<div class="card"><h3>导入源</h3>
<input id="cfgUrl" size="60" placeholder="TVBox 配置 URL"><button class="impBtn" onclick="importUrl()">导入配置</button><br>
<textarea id="cfgText" rows="4" cols="80" placeholder="或粘贴 TVBox 配置 JSON"></textarea><button class="impBtn" onclick="importText()">粘贴导入</button>
<hr>手动加源：<input id="mName" placeholder="名称"><input id="mApi" size="50" placeholder="CMS 接口或 .py 蜘蛛地址">
<select id="mKind"><option value="cms">CMS</option><option value="py">py 蜘蛛</option></select>
<input id="mExt" placeholder="ext(可选)"><button class="impBtn" onclick="addManual()">添加</button>
<hr>导入配置文件：<input type="file" id="cfgFile"><button class="impBtn" onclick="importCfgFile()">导入文件</button><br>导入已有快照：<input type="file" id="snapFile" accept=".gz,.db"><button class="impBtn" onclick="importSnap()">导入快照</button>
<hr>上传 py 蜘蛛（可多选/拖拽）：<input type="file" id="pyFiles" accept=".py" multiple>
<button class="impBtn" onclick="uploadPy()">上传登记</button>
<div id="pyDrop" style="border:1px dashed #555;border-radius:8px;padding:12px;margin:6px 0">把多个 .py 文件拖到这里上传</div>
<div id="importStatus"></div>
<div id="importResult" style="display:none;border:1px solid #2f6fd0;border-radius:8px;padding:10px;margin:8px 0"></div>
<div id="registry"></div></div>
<div class="card"><h3>源列表</h3>
每分类采集页数 <input id="pages" type="number" value="3" min="1" max="100" style="width:60px">
<button onclick="job('check')">全部体检</button><button onclick="openCatPanel(null)">全部采集（选分类）</button>
<button onclick="job('verify4k')" style="background:#7a4a1e">4K验真（疑似条目）</button>
<button onclick="cancelJob()">取消任务</button>
<div id="catPanel" style="display:none;border:1px solid #444;border-radius:8px;padding:10px;margin:8px 0">
<b>选择要采集的分类</b> <span id="catPanelInfo"></span><br>
<button onclick="catSelectAll(true)">全选</button><button onclick="catSelectAll(false)">取消全选</button>
<button onclick="catSelectInvert()">反选</button>
<button onclick="catPreset()">常用预设（短剧/剧集/动漫/综艺/电影）</button>
<button onclick="catPreset4k()" style="background:#7a4a1e">4K预设</button>
<label><input type="checkbox" id="only4k"> 只留疑似4K（标题/备注含4K/2160/UHD/蓝光/杜比）</label>
<span id="cat4kInfo"></span>
<button onclick="startCollectSelected()" style="background:#1e7a34">开始采集选中分类</button>
<button onclick="document.getElementById('catPanel').style.display='none'">关闭</button>
<div id="catGroups"></div><div id="catFailed"></div></div>
<a href="/api/export"><button>导出 fnstream_source_pool.db.gz</button></a>
<hr><label><input type="checkbox" id="autoDel"> 体检不合格自动删除源</label>
健康分低于 <input id="healthThr" type="number" min="0" max="100" style="width:60px">
且连续不合格 <input id="consecThr" type="number" min="1" max="20" style="width:50px"> 次才删（合格清零，未体检不删）
<button onclick="saveSettings()">保存设置</button>
<hr>排序：<select id="sortBy" onchange="saveSort()"><option value="health">健康分</option>
<option value="lat">延迟</option><option value="name">名称</option></select>
<select id="sortOrder" onchange="saveSort()"><option value="desc">从高到低</option>
<option value="asc">从低到高</option></select>（未体检排最后）
<hr><button onclick="selectAll(true)">全选</button><button onclick="selectInvert()">反选</button>
<button onclick="selectAll(false)">取消全选</button> <span id="selInfo">已选 0 个</span>
<button onclick="deleteSelected()">删除选中源</button>
<hr>一键清理源：<select id="cleanScope"><option value="all">全部源</option><option value="invalid">失效源</option>
<option value="unchecked">未体检源</option><option value="disabled">停用源</option></select>
<button onclick="cleanSources()">一键清理</button>
<button onclick="resetAll()" style="background:#8a2020">重置清空</button>
<table><thead><tr><th>选中</th><th>启用</th><th>名称</th><th>类型</th><th>健康</th><th>四段</th><th>延迟</th><th>操作</th></tr></thead>
<tbody id="sources"></tbody></table>
<h4>删除日志</h4><div id="delLog">无</div></div>
<div class="card"><h3>任务日志</h3><div id="log"></div></div>
<div class="card"><h3>片库浏览</h3>
<input id="q" placeholder="搜索标题"><select id="cat"><option value="">全部分类</option>
<option value="dj">短剧</option><option value="ds">剧集</option><option value="dm">动漫</option>
<option value="zy">综艺</option><option value="dy">电影</option><option value="se">少儿</option>
<option value="jl">纪录片</option><option value="ts">听书</option><option value="other">其他</option></select>
<select id="verifySel"><option value="">全部验真状态</option><option value="true">真4K</option>
<option value="fake">假4K</option><option value="unknown">未知</option>
<option value="unverified">未验真</option></select>
<button onclick="loadVideos(1)">搜索</button>
<button onclick="deleteFake4k()" style="background:#8a2020">删除假4K条目</button><span id="vinfo"></span>
<div class="grid" id="videos"></div><button onclick="loadVideos(page-1)">上一页</button>
<button onclick="loadVideos(page+1)">下一页</button></div>
<script>
let page=1;
async function api(path,body,timeoutMs){const ctl=new AbortController();
 const timer=setTimeout(()=>ctl.abort(),timeoutMs||120000);let r;
 try{r=await fetch(path,{method:body?'POST':'GET',signal:ctl.signal,
  headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined})}
 catch(e){clearTimeout(timer);
  throw new Error(e.name==='AbortError'?'请求超时（'+Math.round((timeoutMs||120000)/1000)+'秒），链接太慢或服务无响应，请重试':'网络请求失败：'+e.message)}
 clearTimeout(timer);let d=null;const txt=await r.text();
 try{d=JSON.parse(txt)}catch(e){}
 if(!r.ok)throw new Error((d&&d.error)||('服务返回 '+r.status+(txt?('：'+txt.slice(0,200)):'')));
 if(d===null)throw new Error('服务返回了非 JSON 内容，导入未完成');
 return d}
let impTimer=null;
function importBusy(title){try{const box=document.getElementById('importStatus');box.style.display='block';
 const t0=Date.now();
 const tick=()=>{box.innerHTML='<b>'+esc(title)+' 导入中…</b> 已等待 '+Math.round((Date.now()-t0)/1000)+
  ' 秒（直连优先，慢链接请耐心等待，超时会报错）<div class="impbar"><i></i></div>'};
 tick();clearInterval(impTimer);impTimer=setInterval(tick,500);
 document.querySelectorAll('.impBtn').forEach(b=>b.disabled=true);
 document.getElementById('importResult').style.display='none';
 try{box.scrollIntoView({behavior:'smooth',block:'nearest'})}catch(e){}}catch(e){}}
function importDone(ok,title){try{clearInterval(impTimer);
 document.querySelectorAll('.impBtn').forEach(b=>b.disabled=false);
 const box=document.getElementById('importStatus');
 box.innerHTML=ok?('<b class="ok">'+esc(title)+' 导入完成</b>，结果见下方')
                 :('<b class="bad">'+esc(title)+' 导入失败</b>，原因见下方')}catch(e){try{document.querySelectorAll('.impBtn').forEach(b=>b.disabled=false)}catch(_){}}}
async function runImport(title,fn){importBusy(title);
 try{const r=await fn();importDone(true,title);return r}
 catch(e){importDone(false,title);showImportError(title,e);return null}}
function log(m){document.getElementById('log').textContent+=m+'\\n'}
function showImportResult(title,r){try{
 const box=document.getElementById('importResult');box.style.display='block';
 const rows=[r];(r.warehouses||[]).forEach(w=>{if(!w.error)rows.push(w)});
 const sum=k=>rows.reduce((a,x)=>a+(x[k]||0),0);
 const reasons={};rows.forEach(x=>{Object.entries(x.registry_reasons||{}).forEach(([k,v])=>reasons[k]=(reasons[k]||0)+v)});
 let h='<b>导入结果：'+esc(title)+'</b><br>';
 if(r.format)h+='识别格式：'+esc(r.format)+'<br>';
 if(r.fetch_note)h+=esc(r.fetch_note)+'<br>';
 if(r.note)h+='<b>'+esc(r.note)+'</b><br>';
 if(r.filename)h+='文件：'+esc(r.filename)+(r.name_note?'（'+esc(r.name_note)+'）':'')+'<br>';
 if(r.videos!==undefined&&r.video_sources!==undefined)
  h+='快照含源 '+r.sources+' 个、片目 '+r.videos+' 部、对应关系 '+r.video_sources+' 条<br>';
 h+='新增源 '+(sum('added')+(r.sources_added||0))+' 个，重复跳过 '+sum('duplicate_sources')+' 个，登记不支持 '+sum('registered')+' 个<br>';
 if(Object.keys(reasons).length)h+='登记原因：'+Object.entries(reasons).map(([k,v])=>esc(k)+' ×'+v).join('；')+'<br>';
 if(r.videos_added!==undefined)h+='片目新增 '+r.videos_added+' 部，对应关系新增 '+r.video_sources_added+' 条、跳过 '+r.video_sources_skipped+' 条<br>';
 const after=r.library_after,before=r.library_before;
 if(after)h+='片库变化：源 '+(before?before.sources:'?')+'→'+after.sources+'，片目 '+(before?before.videos:'?')+'→'+after.videos+'，对应关系 '+(before?before.video_sources:'?')+'→'+after.video_sources+'<br>';
 (r.warehouses||[]).forEach(w=>{h+='多仓「'+esc(w.warehouse)+'」：'+(w.error?('失败 '+esc(w.error)):('新增源 '+(w.added||0)+' 个，登记 '+(w.registered||0)+' 个'))+'<br>'});
 if(r.results)h+=r.results.map(x=>esc(x.filename)+'：'+(x.ok?('成功'+(x.added?'（新增源）':'（重复）')):('失败 '+esc(x.error)))).join('<br>');
 box.innerHTML=h;log('导入结果已显示在导入区');
 try{box.scrollIntoView({behavior:'smooth',block:'nearest'})}catch(e){}}catch(e){try{log('导入结果显示异常:'+e.message)}catch(_){}}}
function showImportError(title,e){try{const box=document.getElementById('importResult');box.style.display='block';
 box.innerHTML='<b>导入结果：'+esc(title)+' 失败</b><br><span class="bad">'+esc(e.message)+'</span>';log('错误:'+e.message);
 try{box.scrollIntoView({behavior:'smooth',block:'nearest'})}catch(_){}}catch(_){}}
async function refresh(){const s=await api('/api/stats');
 document.getElementById('stats').textContent=`源 ${s.sources}(启用${s.enabled}) · 片目 ${s.videos} · 对应关系 ${s.video_sources} · 分类 `+
 s.cats.map(c=>c.cat+':'+c.n).join(' ');
 const rows=await api('/api/sources?sort='+sortBy.value+'&order='+sortOrder.value);
 document.getElementById('sources').innerHTML=rows.map(r=>`<tr><td><input type="checkbox" class="sel" value="${r.id}" onchange="selCount()"></td><td><input type="checkbox" ${r.enabled?'checked':''}
  onchange="toggleSrc(${r.id},this.checked)"></td><td>${r.name}<br><small>${r.api}</small></td><td>${r.kind}</td>
  <td>${r.health}</td><td>${[r.linkHome,r.linkCat,r.linkDetail,r.linkPlayer].map(v=>v>0?'✓':(v==0?'✗':'-')).join('/')}</td>
  <td>${r.avgLat>0?r.avgLat+'ms':'-'}</td>
  <td><button onclick="job('check',[${r.id}])">体检</button><button onclick="openCatPanel([${r.id}])">采集</button>
  <button onclick="delSrc(${r.id})">删除</button></td></tr>`).join('')}
async function importUrl(){if(!cfgUrl.value.trim()){showImportError('配置链接',new Error('请先填写配置链接'));return}
 const r=await runImport('配置链接',()=>api('/api/import_config',{url:cfgUrl.value.trim()}));
 if(r){showImportResult('配置链接',r);await refresh().catch(()=>{});loadRegistry()}}
async function importText(){if(!cfgText.value.trim()){showImportError('粘贴导入',new Error('请先粘贴配置内容'));return}
 const r=await runImport('粘贴导入',()=>api('/api/import_config',{text:cfgText.value}));
 if(r){showImportResult('粘贴导入',r);await refresh().catch(()=>{});loadRegistry()}}
async function addManual(){if(!mApi.value.trim()){showImportError('手动加源',new Error('请填写 CMS 接口或 .py 蜘蛛地址'));return}
 const r=await runImport('手动加源',()=>api('/api/sources',{name:mName.value,api:mApi.value.trim(),kind:mKind.value,ext:mExt.value}));
 if(r){showImportResult('手动加源',{format:mKind.value==='py'?'py蜘蛛':'CMS源',added:r.added?1:0,duplicate_sources:r.added?0:1});
  await refresh().catch(()=>{})}}
async function toggleSrc(id,on){await api('/api/sources/toggle',{id,enabled:on?1:0});refresh()}
async function delSrc(id){if(confirm('删除该源及其对应关系?')){await api('/api/sources/delete',{id});refresh()}}
async function job(kind,ids){try{log(JSON.stringify(await api('/api/job',{kind,ids:ids||null,pages:+pages.value})));poll()}catch(e){log('错误:'+e.message)}}
let catPanelIds=null,catData=null;
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function openCatPanel(ids){catPanelIds=ids;const panel=document.getElementById('catPanel');
 panel.style.display='block';catPanelInfo.textContent='正在拉取分类…';catGroups.innerHTML='';catFailed.innerHTML='';
 try{catData=await api('/api/collect_categories',{ids:ids||null});
  catPanelInfo.textContent='共 '+catData.sources+' 个源，勾选分类后开始采集（未勾选不采）';
  catGroups.innerHTML=catData.groups.map(g=>`<div style="margin:8px 0">
   <label><input type="checkbox" class="catGroup" data-cat="${g.cat}" checked onchange="catGroupToggle(this)">
   <b>${esc(g.name)}</b></label> <small>${g.source_count} 个源 · 原始分类：${g.raw.map(r=>esc(r.name)+'('+r.source_count+'源)').join('、')}</small>
   每分类页数 <input type="number" class="catPages" data-cat="${g.cat}" value="${+pages.value||3}" min="1" max="100" style="width:55px"><br>`+
   g.entries.map(e=>`<label style="margin-right:12px"><input type="checkbox" class="catEntry" data-cat="${g.cat}"
     data-source="${e.sourceId}" data-classid="${esc(e.classId)}" data-classname="${esc(e.className)}" data-is4k="${e.is4k?1:0}" checked>
     ${esc(e.className)}${e.is4k?' <b style="color:#ffb84d">[4K]</b>':''}<small>（${esc(e.sourceName)}）</small></label>`).join('')+'</div>').join('')
   ||'<div>没有可选分类（源未返回分类或全部拉取失败）</div>';
  cat4kInfo.textContent='4K分类 '+catData.fourk_entries+' 个'+
   (catData.sources_without_4k.length?'；无4K分类的源：'+catData.sources_without_4k.map(x=>x.name).join('、'):'');
  if(!catData.fourk_entries)cat4kInfo.textContent+='（没有4K分类，4K预设无可勾选）';
  catFailed.innerHTML=catData.failed.length?'<div class="bad">分类拉取失败的源（采集时跳过）：'+
   catData.failed.map(f=>esc(f.name)+'：'+esc(f.error)).join('；')+'</div>':'';
 }catch(e){catPanelInfo.textContent='拉取分类失败：'+e.message}}
function catGroupToggle(box){document.querySelectorAll('.catEntry[data-cat="'+box.dataset.cat+'"]')
 .forEach(x=>x.checked=box.checked)}
function catSelectAll(on){document.querySelectorAll('.catEntry,.catGroup').forEach(x=>x.checked=on)}
function catSelectInvert(){document.querySelectorAll('.catEntry').forEach(x=>x.checked=!x.checked);
 document.querySelectorAll('.catGroup').forEach(g=>{const es=[...document.querySelectorAll(
  '.catEntry[data-cat="'+g.dataset.cat+'"]')];g.checked=es.length&&es.every(x=>x.checked)})}
function catPreset4k(){let n=0;
 document.querySelectorAll('.catEntry').forEach(x=>{x.checked=x.dataset.is4k==='1';if(x.checked)n++});
 document.querySelectorAll('.catGroup').forEach(g=>{const es=[...document.querySelectorAll(
  '.catEntry[data-cat="'+g.dataset.cat+'"]')];g.checked=es.length&&es.every(x=>x.checked)});
 only4k.checked=true;
 log('4K预设：勾选4K分类 '+n+' 个，其它分类已取消，并开启只留疑似4K过滤')}
function catPreset(){const want=['dj','ds','dm','zy','dy'];
 document.querySelectorAll('.catEntry').forEach(x=>x.checked=want.includes(x.dataset.cat));
 document.querySelectorAll('.catGroup').forEach(g=>g.checked=want.includes(g.dataset.cat))}
async function startCollectSelected(){const selection=[...document.querySelectorAll('.catEntry:checked')].map(x=>({
  sourceId:+x.dataset.source,classId:x.dataset.classid,className:x.dataset.classname,cat:x.dataset.cat,
  pages:+(document.querySelector('.catPages[data-cat="'+x.dataset.cat+'"]').value)||+pages.value||3}));
 if(!selection.length){log('未勾选任何分类');return}
 try{log(JSON.stringify(await api('/api/job',{kind:'collect',ids:catPanelIds,pages:+pages.value,selection,only_4k:only4k.checked})));
  document.getElementById('catPanel').style.display='none';poll()}catch(e){log('错误:'+e.message)}}
async function cancelJob(){log(JSON.stringify(await api('/api/job/cancel',{})))}
let polling=false;
async function poll(){if(polling)return;polling=true;
 while(true){const j=await api('/api/job');document.getElementById('log').textContent=j.log.join('\\n');
  if(!j.running)break;await new Promise(r=>setTimeout(r,1000))}
 polling=false;refresh();loadVideos(1)}
async function importCfgFile(){const f=cfgFile.files[0];
 if(!f){showImportError('导入文件',new Error('请先选择要导入的配置文件'));return}
 const r=await runImport(f.name,async()=>api('/api/import_config',{file:await fileB64(f),filename:f.name}));
 if(r){showImportResult(f.name,r);await refresh().catch(()=>{});loadRegistry()}}
async function loadRegistry(){const rows=await api('/api/registry');document.getElementById('registry').innerHTML=rows.length?'<h4>登记不采集/不支持的源（'+rows.length+'）</h4>'+rows.slice(0,50).map(r=>`<div><small>[${r.kind}/${r.status}] ${r.name} ${r.api} — ${r.reason}</small></div>`).join(''):''}
async function importSnap(){const f=snapFile.files[0];
 if(!f){showImportError('导入快照',new Error('请先选择快照文件（.db.gz）'));return}
 const r=await runImport(f.name,async()=>api('/api/import_snapshot',{data:await fileB64(f),filename:f.name}));
 if(r){showImportResult(f.name,r);await refresh().catch(()=>{});loadVideos(1)}}
async function loadVideos(p){if(p<1)p=1;page=p;
 const d=await api(`/api/videos?q=${encodeURIComponent(q.value)}&cat=${cat.value}&verify=${verifySel.value}&page=${p}`);
 vinfo.textContent=`共 ${d.total} 部，第 ${p} 页`;
 videos.innerHTML=d.items.map(v=>`<div class="card" style="max-width:220px">
  <img class="poster" src="${v.pic}" onerror="this.style.display='none'"><br><b>${v.title}</b><br>
  <small>${v.cat} ${v.typeName||''} ${v.year||''} ${v.remarks||''} · ${v.srcCount}源${
   v.verify_status?(' · <b>'+({true:'真4K',fake:'假4K',unknown:'验真未知'})[v.verify_status]+
   (v.verify_width?' '+v.verify_width+'宽':'')+'</b>'):''}</small></div>`).join('')}
async function deleteFake4k(){try{const p=await api('/api/videos/delete_fake4k',{preview:true});
 if(!p.fake_entries){log('没有假4K条目');return}
 if(!confirm('删除假4K条目 '+p.fake_entries+' 条（涉及 '+p.videos+' 部，独占 '+p.orphan_videos+' 部将整部删除）？\n'+p.titles.slice(0,20).join('\n')))return;
 log(JSON.stringify(await api('/api/videos/delete_fake4k',{})));refresh();loadVideos(1);loadDelLog()}catch(e){log('错误:'+e.message)}}
function saveSort(){localStorage.setItem('poolweb_sort',sortBy.value);
 localStorage.setItem('poolweb_order',sortOrder.value);refresh()}
sortBy.value=localStorage.getItem('poolweb_sort')||'health';
sortOrder.value=localStorage.getItem('poolweb_order')||'desc';
function selIds(){return [...document.querySelectorAll('.sel:checked')].map(x=>+x.value)}
function selCount(){selInfo.textContent='已选 '+selIds().length+' 个'}
function selectAll(on){document.querySelectorAll('.sel').forEach(x=>x.checked=on);selCount()}
function selectInvert(){document.querySelectorAll('.sel').forEach(x=>x.checked=!x.checked);selCount()}
async function deleteSelected(){const ids=selIds();if(!ids.length){log('未选中任何源');return}
 try{const p=await api('/api/sources/delete_batch',{ids,preview:true});
  if(!confirm('删除选中 '+p.count+' 个源？\\n'+p.names.join('\\n')+'\\n独占片目 '+p.exclusive_videos+' 部将删除，共享 '+p.shared_videos+' 部保留。'))return;
  log(JSON.stringify(await api('/api/sources/delete_batch',{ids})));refresh();loadDelLog()}catch(e){log('错误:'+e.message)}}
async function cleanSources(){try{const p=await api('/api/sources/clean',{scope:cleanScope.value,preview:true});
  if(!p.count){log('该范围无可清理的源');return}
  if(!confirm('一键清理 '+p.count+' 个源？建议先导出快照备份。\\n'+p.names.slice(0,30).join('\\n')+'\\n独占片目 '+p.exclusive_videos+' 部将删除，共享 '+p.shared_videos+' 部保留。'))return;
  log(JSON.stringify(await api('/api/sources/clean',{scope:cleanScope.value})));refresh();loadDelLog()}catch(e){log('错误:'+e.message)}}
async function resetAll(){if(!confirm('重置清空将删除全部源、片库、设置、日志和上传文件，恢复最初状态。建议先导出快照备份。确定？'))return;
 const t=prompt('不可逆！输入 RESET 确认重置清空');if(t!=='RESET'){log('已取消重置');return}
 try{log(JSON.stringify(await api('/api/reset',{confirm:t})));refresh();loadVideos(1);loadRegistry();loadDelLog();loadSettings()}catch(e){log('错误:'+e.message)}}
async function loadSettings(){const s=await api('/api/settings');autoDel.checked=s.auto_delete;healthThr.value=s.health_threshold;consecThr.value=s.consec_threshold}
async function saveSettings(){try{log('设置已保存 '+JSON.stringify(await api('/api/settings',{auto_delete:autoDel.checked,health_threshold:+healthThr.value,consec_threshold:+consecThr.value})))}catch(e){log('错误:'+e.message)}}
async function loadDelLog(){const rows=await api('/api/delete_log');
 delLog.innerHTML=rows.length?rows.slice(0,30).map(r=>`<div><small>${new Date(r.ts).toLocaleString()} [${r.method}] ${r.sourceName} — ${r.reason}</small></div>`).join(''):'无'}
async function fileB64(f){const buf=await f.arrayBuffer();let bin='';const bytes=new Uint8Array(buf);
 for(let i=0;i<bytes.length;i+=8192)bin+=String.fromCharCode.apply(null,bytes.subarray(i,i+8192));return btoa(bin)}
async function uploadPyFiles(list){const arr=[...list];
 if(!arr.length){showImportError('py文件上传',new Error('请先选择 .py 文件（可多选）'));return}
 const r=await runImport('py文件上传',async()=>{const files=[];
  for(const f of arr)files.push({filename:f.name,data:await fileB64(f)});
  return api('/api/upload_py',{files})});
 if(r){showImportResult('py文件上传',{format:'py蜘蛛文件',added:r.results.filter(x=>x.ok&&x.added).length,
   duplicate_sources:r.results.filter(x=>x.ok&&!x.added).length,registered:r.fail_count,results:r.results});
  await refresh().catch(()=>{})}}
async function uploadPy(){uploadPyFiles(pyFiles.files)}
pyDrop.ondragover=e=>{e.preventDefault();pyDrop.style.borderColor='#2f6fd0'};
pyDrop.ondragleave=()=>pyDrop.style.borderColor='#555';
pyDrop.ondrop=e=>{e.preventDefault();pyDrop.style.borderColor='#555';uploadPyFiles(e.dataTransfer.files)};
refresh();loadVideos(1);loadRegistry();loadSettings();loadDelLog();poll();
</script></body></html>"""

class Job:
    def __init__(self):
        self.running = False
        self.log = []
        self.cancel = threading.Event()
    def say(self, msg):
        self.log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
        self.log = self.log[-500:]

class App:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.db = PoolDB(os.path.join(data_dir, "poolweb.db"))
        self.job = Job()

    def start_job(self, kind, ids, pages, selection=None, only_4k=False):
        if self.job.running:
            raise ValueError("已有任务在运行")
        if ids:
            srcs = [self.db.one("SELECT * FROM sources WHERE id=?", (i,)) for i in ids]
            srcs = [s for s in srcs if s]
        else:
            srcs = self.db.q("SELECT * FROM sources WHERE enabled=1 ORDER BY health DESC")
        if not srcs and kind != "verify4k":
            raise ValueError("没有可处理的源")
        # selection: [{sourceId,classId,className,cat,pages}]，只采勾选分类
        sel_by_src = None
        if kind == "collect" and selection is not None:
            if not selection:
                raise ValueError("未勾选任何分类")
            sel_by_src = {}
            for s in selection:
                sel_by_src.setdefault(int(s["sourceId"]), []).append(
                    {"id": s.get("classId") or "", "name": s.get("className") or "",
                     "cat": s.get("cat") or map_cat(s.get("className") or ""),
                     "pages": max(1, min(100, int(s.get("pages") or pages)))})
        self.job = Job()
        self.job.running = True
        def run():
            cat_stats = {}
            collect_stats = {}
            try:
                if kind == "verify4k":
                    counts = verify_4k(self.db, self.data_dir, source_ids=ids or None,
                                       progress=self.job.say, cancel=self.job.cancel)
                    self.job.say(f"验真报告：疑似 {counts['total']} 条，真4K {counts['true']}，"
                                 f"假4K {counts['fake']}，未知 {counts['unknown']}")
                    self.job.say("任务结束 " + json.dumps(self.db.stats(), ensure_ascii=False))
                    return
                for src in srcs:
                    if self.job.cancel.is_set():
                        self.job.say("任务已取消"); break
                    try:
                        if kind == "check":
                            settings = get_settings(self.db)
                            r = check_source(self.db, src, self.data_dir,
                                             health_threshold=settings["health_threshold"])
                            self.job.say(f"体检 {src['name']}: 健康{r['health']} 延迟{r['lat']}ms {r['stages']} {r['errMsg']}")
                            deleted = maybe_auto_delete(self.db, src["id"], settings, self.data_dir)
                            if deleted:
                                self.job.say(f"自动删除不合格源 {deleted['name']}：{deleted['reason']}")
                        else:
                            src_sel = None
                            if sel_by_src is not None:
                                src_sel = sel_by_src.get(src["id"])
                                if not src_sel:
                                    self.job.say(f"跳过 {src['name']}：未勾选该源分类（或分类拉取失败）")
                                    continue
                            n = collect_source(self.db, src, self.data_dir, pages=pages,
                                               progress=self.job.say, cancel=self.job.cancel,
                                               selection=src_sel, cat_stats=cat_stats,
                                               only_4k=only_4k, collect_stats=collect_stats)
                            self.job.say(f"采集 {src['name']} 完成入库 {n}")
                    except InterruptedError:
                        self.job.say("任务已取消"); break
                    except Exception as e:
                        self.job.say(f"{src['name']} 失败: {type(e).__name__} {e}")
                if kind == "collect" and only_4k:
                    self.job.say(f"只留疑似4K过滤：跳过 {collect_stats.get('skipped_4k', 0)} 条")
                if kind == "collect" and cat_stats:
                    self.job.say("各分类采集条数：" + "，".join(
                        f"{CAT_NAMES[c]} {cat_stats[c]}" for c in CAT_ORDER if c in cat_stats))
                self.job.say("任务结束 " + json.dumps(self.db.stats(), ensure_ascii=False))
            finally:
                self.job.running = False
        threading.Thread(target=run, daemon=True).start()
        return {"started": kind, "sources": len(srcs)}

def make_handler(app):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        def read_json(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_SNAPSHOT_BYTES:
                raise ValueError("请求过大")
            return json.loads(self.rfile.read(n) or b"{}")
        def do_GET(self):
            try:
                p = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(p.query)
                if p.path == "/":
                    body = INDEX_HTML.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body)
                elif p.path == "/api/stats":
                    self.send_json(app.db.stats())
                elif p.path == "/api/sources":
                    rows = app.db.q("SELECT * FROM sources ORDER BY id")
                    self.send_json(sort_sources(rows, (qs.get("sort") or ["health"])[0],
                                                (qs.get("order") or ["desc"])[0]))
                elif p.path == "/api/registry":
                    self.send_json(app.db.q("SELECT * FROM import_registry ORDER BY id DESC LIMIT 500"))
                elif p.path == "/api/job":
                    self.send_json({"running": app.job.running, "log": app.job.log})
                elif p.path == "/api/settings":
                    self.send_json(get_settings(app.db))
                elif p.path == "/api/delete_log":
                    self.send_json(app.db.q("SELECT * FROM delete_log ORDER BY id DESC LIMIT 200"))
                elif p.path == "/api/videos":
                    q = (qs.get("q") or [""])[0]; cat = (qs.get("cat") or [""])[0]
                    verify = (qs.get("verify") or [""])[0]
                    page = max(1, int((qs.get("page") or ["1"])[0])); size = 48
                    where, args = [], []
                    if q:
                        where.append("(title LIKE ? OR normTitle LIKE ?)")
                        args += [f"%{q}%", f"%{norm_title(q)}%"]
                    if cat:
                        where.append("cat=?"); args.append(cat)
                    if verify in ("true", "fake", "unknown"):
                        where.append("vid IN (SELECT vid FROM verify_results WHERE status=?)")
                        args.append(verify)
                    elif verify == "unverified":
                        where.append("vid NOT IN (SELECT vid FROM verify_results)")
                    w = (" WHERE " + " AND ".join(where)) if where else ""
                    total = app.db.one(f"SELECT COUNT(*) n FROM videos{w}", args)["n"]
                    items = app.db.q(
                        f"SELECT videos.*,COALESCE((SELECT status FROM verify_results"
                        f" WHERE vid=videos.vid ORDER BY CASE status WHEN 'true' THEN 0"
                        f" WHEN 'fake' THEN 1 ELSE 2 END LIMIT 1),'') AS verify_status,"
                        f"COALESCE((SELECT MAX(width) FROM verify_results WHERE vid=videos.vid),0)"
                        f" AS verify_width FROM videos{w} ORDER BY lastSeen DESC LIMIT ? OFFSET ?",
                        args + [size, (page - 1) * size])
                    self.send_json({"total": total, "page": page, "items": items})
                elif p.path == "/api/export":
                    tmp = os.path.join(app.data_dir, SNAPSHOT_FILENAME)
                    counts = export_snapshot(app.db, tmp)
                    with open(tmp, "rb") as f:
                        body = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/gzip")
                    self.send_header("Content-Disposition", 'attachment; filename="' + SNAPSHOT_FILENAME + '"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body)
                else:
                    self.send_json({"error": "not found"}, 404)
            except Exception as e:
                self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
        def do_POST(self):
            try:
                p = urllib.parse.urlparse(self.path).path
                body = self.read_json()
                if p == "/api/import_config":
                    deadline = time.time() + 110
                    if (body.get("url") or "").strip():
                        origin = body["url"].strip()
                        text, fetch_note = fetch_config_text(origin)
                    elif body.get("file"):
                        try:
                            text = base64.b64decode(body["file"]).decode("utf-8", "replace")
                        except Exception as e:
                            raise ValueError(f"导入文件解码失败：{e}")
                        origin = body.get("filename") or "文件导入"
                    elif (body.get("text") or "").strip():
                        text, origin = body["text"], "粘贴导入"
                    else:
                        raise ValueError("导入内容为空：请填写链接、粘贴内容或选择文件")
                    if not text.strip():
                        raise ValueError("导入内容为空（链接返回了空内容或文件为空）")
                    parsed = parse_any_format(text, origin)
                    report = import_parsed(app.db, parsed)
                    if 'fetch_note' in locals() and fetch_note:
                        report["fetch_note"] = fetch_note
                    if not report["added"] and report["duplicate_sources"]:
                        report["note"] = "全部为已导入过的重复源，未新增（源已在列表中）"
                    # 多仓 urls 展开一层，整体 110 秒截止，超时逐仓点名不挂死
                    wh_reports = []
                    for wh in parsed.get("warehouses") or []:
                        remain = deadline - time.time()
                        if remain < 3:
                            wh_reports.append({"warehouse": wh["name"] or wh["url"],
                                               "error": "导入总时长超限（110秒），该仓未拉取，请单独导入该仓链接"})
                            continue
                        try:
                            wh_text, _note = fetch_config_text(wh["url"])
                            wh_parsed = parse_any_format(wh_text, wh["url"])
                            wh_reports.append({"warehouse": wh["name"] or wh["url"],
                                               **import_parsed(app.db, wh_parsed)})
                        except Exception as e:
                            wh_reports.append({"warehouse": wh["name"] or wh["url"],
                                               "error": f"{type(e).__name__}: {e}"})
                    if wh_reports:
                        report["warehouses"] = wh_reports
                    total_added = report["added"] + sum(w.get("added", 0) for w in wh_reports)
                    total_reg = report["registered"] + sum(w.get("registered", 0) for w in wh_reports)
                    total_dup = report["duplicate_sources"] + sum(
                        w.get("duplicate_sources", 0) for w in wh_reports)
                    if not total_added and not total_reg and not total_dup and not wh_reports:
                        raise ValueError("未识别出可导入的源：内容格式不支持或源列表为空"
                                         f"（识别格式 {report['format']}）")
                    if wh_reports and not total_added and not total_reg and not total_dup:
                        errs = "；".join(w.get("error", "") for w in wh_reports if w.get("error"))
                        raise ValueError("多仓导入全部失败：" + (errs or "各仓均无可导入源"))
                    self.send_json(report)
                elif p == "/api/sources":
                    api = (body.get("api") or "").strip()
                    if not api:
                        raise ValueError("api 不能为空")
                    if api.startswith("http"):
                        check_url_allowed(api)
                    sid, added = app.db.add_source(body.get("name") or api, api,
                                                   body.get("kind") or guess_kind(api),
                                                   body.get("ext") or "", "手动添加")
                    self.send_json({"id": sid, "added": added})
                elif p == "/api/sources/toggle":
                    app.db.exec("UPDATE sources SET enabled=? WHERE id=?", (body.get("enabled", 1), body["id"]))
                    self.send_json({"ok": True})
                elif p == "/api/sources/delete":
                    self.send_json(delete_sources(app.db, [body["id"]], method="single",
                                                  reason="手动删除单个源", data_dir=app.data_dir))
                elif p == "/api/sources/delete_batch":
                    if body.get("preview"):
                        self.send_json(delete_preview(app.db, body.get("ids") or []))
                    else:
                        self.send_json(delete_sources(app.db, body.get("ids") or [],
                                                      method="selected", reason="选中批量删除",
                                                      data_dir=app.data_dir))
                elif p == "/api/sources/clean":
                    ids = clean_scope_ids(app.db, body.get("scope") or "all")
                    if body.get("preview"):
                        self.send_json(delete_preview(app.db, ids))
                    else:
                        self.send_json(delete_sources(app.db, ids, method="clean",
                                                      reason=f"一键清理范围={body.get('scope')}",
                                                      data_dir=app.data_dir))
                elif p == "/api/settings":
                    self.send_json(save_settings(app.db, body))
                elif p == "/api/reset":
                    if body.get("confirm") != "RESET":
                        raise ValueError("重置清空需输入 RESET 确认")
                    self.send_json(reset_all(app.db, app.data_dir))
                elif p == "/api/upload_py":
                    if not body.get("files"):
                        raise ValueError("未选择 py 文件")
                    self.send_json(upload_py_files(app.db, app.data_dir, body["files"]))
                elif p == "/api/collect_categories":
                    self.send_json(list_collect_categories(app.db, app.data_dir,
                                                           ids=body.get("ids") or None))
                elif p == "/api/job":
                    self.send_json(app.start_job(body.get("kind"), body.get("ids"),
                                                 max(1, min(100, int(body.get("pages") or 3))),
                                                 selection=body.get("selection"),
                                                 only_4k=bool(body.get("only_4k"))))
                elif p == "/api/videos/delete_fake4k":
                    self.send_json(delete_fake_4k(app.db, preview=bool(body.get("preview"))))
                elif p == "/api/job/cancel":
                    app.job.cancel.set()
                    self.send_json({"ok": True})
                elif p == "/api/import_snapshot":
                    if not body.get("data"):
                        raise ValueError("未选择快照文件")
                    try:
                        data = base64.b64decode(body["data"])
                    except Exception as e:
                        raise ValueError(f"快照文件解码失败：{e}")
                    self.send_json(import_snapshot(app.db, data, body.get("filename") or ""))
                else:
                    self.send_json({"error": "not found"}, 404)
            except Exception as e:
                self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
    return H

def main():
    ap = argparse.ArgumentParser(description="PoolWeb 源池工具")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--data", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
    args = ap.parse_args()
    app = App(args.data)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"PoolWeb {VERSION} 已启动: http://{args.host}:{args.port}  数据目录: {args.data}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
