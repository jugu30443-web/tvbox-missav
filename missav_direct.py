#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MissAV 直连版 TVBox Python 源（不需要桥接 / 不需要 VPS）
==============================================================================
TVBox_py / 影视仓 py 版 / catTV / MisaTV 等支持 py 蜘蛛的客户端直接可用：

  {"key":"missav_direct","name":"💥MissAV直连💥","type":3,
   "api":"<这个 py 的地址>","searchable":1,"quickSearch":1}

⚠ 唯一前提：客户端内置的 Python 里要有 curl_cffi。
   missav.ai 挂 Cloudflare，普通 requests / urllib 会 403 "Just a moment..."；
   只有 curl_cffi（伪装 Chrome TLS 指纹）能过。
   本文件会自动挑引擎：curl_cffi → requests → urllib，没有 curl_cffi 时能跑但会被 403。
   自检：python3 missav_direct.py --check

接口：homeContent / homeVideoContent / categoryContent / detailContent /
      searchContent / playerContent
播放：parse=0，直出 c.surrit.com 的 m3u8，header 里带 Referer（防盗链要用）
==============================================================================
"""
import gzip
import re
import ssl
import time
import urllib.parse
import urllib.error
import urllib.request
import zlib

try:
    from base.spider import Spider as SpiderBase
except Exception:
    class SpiderBase(object):
        def getCache(self, key):
            return None

        def setCache(self, key, value):
            return "fail"

        def delCache(self, key):
            return "fail"

# ============================== 站点参数 ==============================
SITE = "https://missav123.com"
# 主域挂 Cloudflare 盾（需要 curl_cffi）；镜像站普通 requests 就能 200
SITE_FALLBACKS = ["https://missav.ai", "https://missav.ws", "https://missav.com"]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
REFERER = SITE + "/"
TIMEOUT = 20
PAGE_SIZE = 12
GENRES_MAX = 40
IMPERSONATE_POOL = ["chrome131", "chrome124", "chrome120", "safari17_2_ios", "chrome110"]

CLASSES = [
    ("新作上市", "new"),
    ("最近更新", "release"),
    ("今日热门", "today-hot"),
    ("中文字幕", "chinese-subtitle"),
    ("无码流出", "uncensored-leak"),
]

# ============================== 抓取引擎 ==============================
try:
    from curl_cffi import requests as _cffi
except Exception:
    _cffi = None
try:
    import requests as _requests
except Exception:
    _requests = None

# ============================== P.A.C.K.E.R. 解混淆 ==============================
_PACKER_CALL_RE = re.compile(
    r"eval\(function\(p,a,c,k,e,d\)\{.*?\}\(\s*"
    r"'(?P<p>(?:\\.|[^'\\])*)'\s*,\s*(?P<a>\d+)\s*,\s*(?P<c>\d+)\s*,\s*"
    r"'(?P<k>(?:\\.|[^'\\])*)'\s*\.split\(\s*'\|'\s*\)", re.S)


def _packer_unescape(s):
    return s.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _packer_decode_one(match):
    """把一条 eval(function(p,a,c,k,e,d){...})('p',a,c,'k'.split('|')) 还原成明文 JS"""
    p = _packer_unescape(match.group("p"))
    a = int(match.group("a"))
    c = int(match.group("c"))
    k = [_packer_unescape(x) for x in match.group("k").split("|")]
    words = k[:] + [""] * max(0, c - len(k))

    def repl(mo):
        tok = mo.group(0)
        try:
            idx = int(tok, a)
        except Exception:
            return tok
        if 0 <= idx < len(words) and words[idx]:
            return words[idx]
        return tok

    return re.sub(r"\b[0-9a-zA-Z]+\b", repl, p)


def unpack_packer(html, depth=2):
    """解出页面里所有 P.A.C.K.E.R. eval 块（支持嵌套二次打包），返回明文 JS 列表"""
    out = []
    if not html or depth <= 0:
        return out
    for m in _PACKER_CALL_RE.finditer(html):
        code = _packer_decode_one(m)
        out.append(code)
        if "eval(function(p,a,c,k,e,d)" in code:
            out.extend(unpack_packer(code, depth - 1))
    return out


# ============================== Spider ==============================
class Spider(SpiderBase):
    def __init__(self):
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self._cffi_sess = None
        self._req_sess = None
        self._imp = None
        self.site = SITE
        self.last_error = ""
        self._genres_cache = (0.0, [])
        self.engine = self._pick_engine()

    # ---------- 基础 ----------
    @staticmethod
    def _pick_engine():
        if _cffi is not None:
            return "curl_cffi"
        if _requests is not None:
            return "requests"
        return "urllib"

    def getName(self):
        return "MissAV直连"

    def init(self, extend=""):
        self.engine = self._pick_engine()
        return True

    def isVideoFormat(self, url):
        u = (url or "").lower()
        return ".m3u8" in u or ".mp4" in u

    def manualVideoCheck(self):
        return False

    def destroy(self):
        self._cffi_sess = None
        self._req_sess = None

    # ---------- HTTP ----------
    @staticmethod
    def _headers():
        return {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": REFERER,
        }

    def _engines(self):
        order = []
        if _cffi is not None:
            order.append("curl_cffi")
        if _requests is not None:
            order.append("requests")
        order.append("urllib")
        return order

    def _cffi_get(self, url):
        """curl_cffi 取页面；Cloudflare 偶尔按 TLS 指纹挑战，403 就换指纹重试"""
        if not isinstance(self._cffi_sess, dict):
            self._cffi_sess = {}
        order = ([self._imp] if self._imp else []) + [x for x in IMPERSONATE_POOL if x != self._imp]
        for imp in order:
            sess = self._cffi_sess.get(imp)
            if sess is None:
                try:
                    sess = _cffi.Session(impersonate=imp)
                except Exception:
                    continue
                self._cffi_sess[imp] = sess
            try:
                r = sess.get(url, timeout=TIMEOUT)
            except Exception:
                continue
            if r.status_code == 200:
                self._imp = imp
                return r.text
        return ""

    def _fetch_with(self, eng, url):
        """返回 (text, 状态码/错误说明)"""
        if eng == "curl_cffi":
            return self._cffi_get(url), ""
        if eng == "requests":
            if self._req_sess is None:
                self._req_sess = _requests.Session()
            r = self._req_sess.get(url, headers=self._headers(), timeout=TIMEOUT)
            return (r.text, "") if r.status_code == 200 else ("", "HTTP %s" % r.status_code)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
                raw = r.read()
                enc = (r.headers.get("Content-Encoding") or "").lower()
                if enc == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                elif enc == "deflate":
                    try:
                        raw = zlib.decompress(raw)
                    except Exception:
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                return raw.decode("utf-8", "ignore"), ""
        except urllib.error.HTTPError as e:
            return "", "HTTP %s" % e.code
        except Exception as e:
            return "", "EXC %s %s" % (type(e).__name__, str(e)[:60])

    def _fetch(self, url, retries=2):
        err = ""
        hosts = [self.site] + [h for h in SITE_FALLBACKS if h != self.site]
        for _ in range(max(1, retries)):
            for host in hosts:
                u = url if host == self.site else url.replace(self.site, host)
                for eng in self._engines():
                    try:
                        text, code = self._fetch_with(eng, u)
                    except Exception as e:
                        text, code = "", "EXC %s %s" % (type(e).__name__, str(e)[:60])
                    if text:
                        if eng != self.engine:
                            self.engine = eng
                        if host != self.site:
                            self.site = host
                        self.last_error = ""
                        return text
                    err = "%s/%s: %s" % (host.replace("https://", ""), eng, code or "empty")
            time.sleep(0.6)
        self.last_error = err or "empty"
        return ""

    # ---------- 解析小工具 ----------
    @staticmethod
    def _clean(text):
        if not text:
            return ""
        s = re.sub(r"<[^>]+>", "", str(text))
        for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&quot;", '"'),
                     ("&#39;", "'"), ("&lt;", "<"), ("&gt;", ">")):
            s = s.replace(a, b)
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _slug(href):
        try:
            path = urllib.parse.urlparse(str(href)).path.strip("/")
            return path.split("/")[-1] if path else ""
        except Exception:
            return ""

    @staticmethod
    def _pagecount(html, page):
        nums = [int(x) for x in re.findall(r"[?&]page=(\d+)", html or "")]
        if nums:
            return max(nums + [page])
        return page + 1 if (html or "").count('class="thumbnail group"') >= PAGE_SIZE else page

    def _parse_cards(self, html):
        """div.thumbnail.group 卡片 -> [{vod_id, vod_name, vod_pic, vod_remarks}]"""
        items, seen = [], set()
        if not html:
            return items
        starts = [m.start() for m in re.finditer(r'<div[^>]*class="[^"]*\bthumbnail\b[^"]*"[^>]*>', html)]
        for i, s in enumerate(starts):
            e = starts[i + 1] if i + 1 < len(starts) else min(len(html), s + 4000)
            block = html[s:e]
            m = re.search(r'<a[^>]+href="([^"]+)"', block)
            if not m:
                continue
            vid = self._slug(m.group(1))
            if not vid or vid in seen:
                continue
            seen.add(vid)
            alt = re.search(r'<img[^>]+alt="([^"]*)"', block)
            pic = re.search(r'<img[^>]+data-src="([^"]+)"', block)
            dur = re.search(r">\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*<", block)
            items.append({
                "vod_id": vid,
                "vod_name": self._clean(alt.group(1)) if alt else vid,
                "vod_pic": (pic.group(1) if pic else ""),
                "vod_remarks": (dur.group(1) if dur else ""),
            })
        return items

    def _genres_list(self):
        ts, cached = self._genres_cache
        if cached and time.time() - ts < 1800:
            return cached
        out, seen = [], set()
        html = self._fetch(self.site + "/genres")
        for raw in re.findall(r'href="[^"]*?/genres/([^"/?]+)"', html or ""):
            name = urllib.parse.unquote(raw).strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
            if len(out) >= GENRES_MAX:
                break
        self._genres_cache = (time.time(), out)
        return out

    # ---------- 详情页解析 ----------
    def _parse_meta(self, html):
        def og(name):
            m = re.search(r'<meta[^>]+property=["\']og:%s["\'][^>]+content=["\']([^"\']*)'
                          % re.escape(name), html or "", re.I)
            return self._clean(m.group(1)) if m else ""

        m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S)
        title = og("title") or (self._clean(m.group(1)) if m else "")
        pic = og("image")
        actor = og("video:actor")
        director = og("video:director")
        date = og("video:release_date")
        dur_sec = og("video:duration")

        genres = []
        for gm in re.finditer(r'href="[^"]*?/genres/([^"/?]+)"', html or ""):
            g = urllib.parse.unquote(gm.group(1)).strip()
            if g and g not in genres:
                genres.append(g)
        genres = genres[:6]

        series = ""
        gm = re.search(r"<span>\s*系列\s*[:：]\s*</span>\s*<a[^>]*>(.*?)</a>", html or "", re.S)
        if gm:
            series = self._clean(re.sub(r"<[^>]+>", "", gm.group(1)))

        dvd = ""
        gm = re.search(r"<span>\s*番号\s*[:：]\s*</span>\s*<span[^>]*>(.*?)</span>", html or "", re.S)
        if gm:
            dvd = self._clean(gm.group(1))

        dur = ""
        if dur_sec and str(dur_sec).isdigit():
            sec = int(dur_sec)
            dur = "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)

        parts = []
        if dvd:
            parts.append("番号: %s" % dvd)
        if date:
            parts.append("发行日期: %s" % date)
        if dur:
            parts.append("时长: %s" % dur)
        if genres:
            parts.append("类型: %s" % " / ".join(genres))
        if series:
            parts.append("系列: %s" % series)
        if title:
            parts.append(title)

        return {
            "title": title,
            "pic": pic if pic.startswith("http") else (("https:" + pic) if pic.startswith("//") else pic),
            "year": (date or "")[:4],
            "actor": actor,
            "director": director,
            "genres": " / ".join(genres),
            "duration": dur,
            "content": "\n".join(parts),
        }

    def _parse_sources(self, html):
        """从详情页 P.A.C.K.E.R. 混淆里解出 source / source1280 / source842 三条 m3u8"""
        srcs = {}
        for code in unpack_packer(html):
            for m in re.finditer(r"(source1280|source842|source)\s*=\s*['\"]([^'\"]+)['\"]", code):
                k, v = m.group(1), m.group(2).replace("\\/", "/")
                if ".m3u8" in v or ".mp4" in v:
                    srcs.setdefault(k, v)
        if not srcs:
            m = re.search(r"https?://[^\s'\"<>]+?\.m3u8[^\s'\"<>]*", html or "")
            if m:
                srcs["source"] = m.group(0).replace("\\/", "/")
        return srcs

    # ============================== TVBox 五接口 ==============================
    def _diag_item(self):
        """首页列表为空时，塞一条诊断信息，方便在客户端里直接看到原因"""
        info = []
        try:
            import curl_cffi as _cc
            info.append("curl_cffi=%s" % getattr(_cc, "__version__", "有"))
        except Exception as e:
            info.append("curl_cffi=无(%s)" % type(e).__name__)
        try:
            import requests as _rq
            info.append("requests=%s" % getattr(_rq, "__version__", "有"))
        except Exception:
            info.append("requests=无")
        info.append("引擎=%s" % self.engine)
        if self.last_error:
            info.append("错误=%s" % self.last_error[:80])
        return {"vod_id": "diag:", "vod_name": "🔧诊断 " + " | ".join(info),
                "vod_pic": "", "vod_remarks": ""}

    def homeContent(self, filter=False):
        classes = [{"type_name": n, "type_id": i} for n, i in CLASSES]
        for g in self._genres_list():
            classes.append({"type_name": g, "type_id": "genre:" + g})
        lst = self._parse_cards(self._fetch(self.site + "/new"))
        if not lst:
            lst = [self._diag_item()]
        return {"class": classes, "list": lst[:24]}

    def homeVideoContent(self):
        return {"list": self._parse_cards(self._fetch(self.site + "/new"))[:24]}

    def categoryContent(self, tid, pg=1, filter=False, extend=None):
        try:
            page = max(1, int(pg))
        except Exception:
            page = 1
        tid = str(tid or "new")
        if tid.startswith("genre:"):
            g = tid.split(":", 1)[1]
            url = "%s/genres/%s?page=%d" % (self.site, urllib.parse.quote(g), page)
        else:
            url = "%s/%s?page=%d" % (self.site, tid.strip("/"), page)
        html = self._fetch(url)
        lst = self._parse_cards(html)
        if not lst and page == 1:
            lst = [self._diag_item()]
        pc = self._pagecount(html, page)
        return {"list": lst, "page": page, "pagecount": pc, "limit": PAGE_SIZE, "total": pc * PAGE_SIZE}

    def searchContent(self, key, quick=False, pg=1):
        try:
            page = max(1, int(pg))
        except Exception:
            page = 1
        if not key:
            return {"list": [], "page": 1, "pagecount": 1, "limit": PAGE_SIZE, "total": 0}
        url = "%s/search/%s?page=%d" % (self.site, urllib.parse.quote(str(key)), page)
        html = self._fetch(url)
        lst = self._parse_cards(html)
        pc = self._pagecount(html, page)
        return {"list": lst, "page": page, "pagecount": pc, "limit": PAGE_SIZE, "total": pc * PAGE_SIZE}

    def detailContent(self, ids):
        vid = ids[0] if isinstance(ids, (list, tuple)) else str(ids)
        vid = self._slug(vid) or str(vid or "")
        if not vid:
            return {"list": []}
        html = self._fetch("%s/%s" % (self.site, vid))
        if not html:
            return {"list": []}
        meta = self._parse_meta(html)
        sources = self._parse_sources(html)

        # 无效番号：站点会把未知路径回退成首页（无 og:video:* 也无 m3u8）
        if not sources and not meta["duration"] and not meta["year"]:
            return {"list": []}

        lines, urls, seen = [], [], set()
        for label, key in (("自动线路", "source"), ("1080P", "source1280"), ("720P", "source842")):
            u = sources.get(key)
            if not u or u in seen:
                continue
            seen.add(u)
            m = re.search(r"/(\d{3,4})p/", u)
            if m:
                label = m.group(1) + "P"
            lines.append(label)
            urls.append("正片$" + u)
        if not lines:
            return {"list": []}

        return {"list": [{
            "vod_id": vid,
            "vod_name": meta["title"] or vid,
            "vod_pic": meta["pic"],
            "vod_year": meta["year"],
            "vod_area": "日本",
            "vod_actor": meta["actor"],
            "vod_director": meta["director"],
            "vod_type": meta["genres"],
            "vod_remarks": meta["duration"] or "高清",
            "vod_content": meta["content"],
            "vod_play_from": "$$$".join(lines),
            "vod_play_url": "$$$".join(urls),
        }]}

    def playerContent(self, flag, id, vipFlags=None):
        u = str(id or "").strip()
        if "$" in u:
            u = u.split("$", 1)[1].strip()
        return {"parse": 0, "playUrl": "", "url": u,
                "header": {"User-Agent": UA, "Referer": self.site + "/"}}

    def localProxy(self, param):
        return [200, "text/plain", b"", {}]

    def action(self, action):
        return {"code": 200, "content": "", "type": "text/plain"}


# ============================== 自检 ==============================
if __name__ == "__main__":
    import sys

    sp = Spider()
    sp.init()
    print("engine:", sp.engine, "| curl_cffi:", _cffi is not None, "| requests:", _requests is not None)

    if "--check" in sys.argv:
        if _cffi is None:
            print("!! 没有 curl_cffi：能跑但会被 Cloudflare 403 挡，请用桥接版")
        else:
            t = sp._fetch(SITE + "/new")
            print("fetch /new:", ("OK %d bytes" % len(t)) if t else "FAIL")
        raise SystemExit(0)

    h = sp.homeContent()
    print("home class:", len(h["class"]), "list:", len(h["list"]))
    c = sp.categoryContent("new", 1)
    print("category:", len(c["list"]), "pagecount", c["pagecount"])
    if c["list"]:
        vid = c["list"][0]["vod_id"]
        print("  first:", vid, c["list"][0]["vod_name"][:30])
        d = sp.detailContent([vid])["list"]
        print("detail:", len(d), (d[0]["vod_play_from"] if d else ""))
        if d:
            p = sp.playerContent("", d[0]["vod_play_url"].split("$$$")[0], [])
            print("player:", p["parse"], p["url"][:90])
    print("search 中文:", len(sp.searchContent("中文", False, 1)["list"]))
    print("detail dm339 (无效):", len(sp.detailContent(["dm339"])["list"]))
