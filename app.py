# -*- coding: utf-8 -*-
"""
Bảng tin tổng hợp tự động - chạy hoàn toàn trên máy bạn.
Mở web nội bộ tại http://127.0.0.1:5000  (không tốn token AI).
Chỉ đọc/ghi trong thư mục chứa file này (E:\\Mine\\AI\\NEWS).
"""
import os
import sys
import re
import json
import time
import socket
import difflib
import logging
import threading
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import requests
import feedparser
import local_mt
import highlights
import relevance
import events
from bs4 import BeautifulSoup
from deep_translator import GoogleTranslator
from flask import Flask, jsonify, request, render_template, render_template_string, send_from_directory, abort

# ---------------------------------------------------------------- thiết lập
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE, "cache")
EXPORT_DIR = os.path.join(BASE, "exports")
SOURCES_FILE = os.path.join(BASE, "sources.json")
FAV_FILE = os.path.join(BASE, "favorites.json")
TRANS_FILE = os.path.join(CACHE_DIR, "_dich_vinai2.json")    # bộ nhớ bản dịch (file cũ _dich.json không dùng nữa)
ASSETS_DIR = os.path.join(BASE, "assets")        # logo NEWS (chữ trắng, nền đen, Times New Roman)
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(EXPORT_DIR, exist_ok=True)


def _favicon_data():
    try:
        import base64
        with open(os.path.join(ASSETS_DIR, "favicon.png"), "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()
    except Exception:
        return ""


FAVICON = _favicon_data()

HOST, PORT = "127.0.0.1", 5000
VN = timezone(timedelta(hours=7))
MT_TAG = "vinai2" if local_mt.available() else "online"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HTTP_TIMEOUT = 12
MAX_PER_SOURCE = 8       # tối đa số bài lấy từ mỗi báo
MAX_PER_TOPIC = 80       # tối đa số bài giữ lại cho mỗi chủ đề
OVERVIEW_COUNT = 7       # số ý trong "Tóm tắt tổng quan nhanh"
MODES = {
    "yesterday": "Tin ngày hôm qua",
    "24h": "Tin 24 giờ gần nhất",
    "48h": "Tin 48 giờ gần nhất",
}

app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

with open(SOURCES_FILE, "r", encoding="utf-8") as _f:
    SOURCES = json.load(_f)
TOPICS = {}
for _g in SOURCES["groups"]:
    for _t in _g["topics"]:
        _t["group"] = _g["name"]
        TOPICS[_t["id"]] = _t


# ---------------------------------------------------------------- thời gian
def now_vn():
    return datetime.now(VN)


def time_window(mode):
    """Trả về (bắt đầu, kết thúc) theo giờ Việt Nam."""
    now = now_vn()
    if mode == "24h":
        return now - timedelta(hours=24), now
    if mode == "48h":
        return now - timedelta(hours=48), now
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return today0 - timedelta(days=1), today0     # 00:00 -> 23:59:59 hôm qua


# ---------------------------------------------------------------- tiện ích văn bản
def clean_text(raw, limit=400):
    if not raw:
        return ""
    txt = BeautifulSoup(raw, "html.parser").get_text(" ")
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > limit:
        cut = txt[:limit].rsplit(" ", 1)[0]
        txt = cut + "…"
    return txt


def norm_title(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similar(a, b):
    """Hai tiêu đề (đã chuẩn hóa) có quá giống nhau không."""
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = set(a.split()), set(b.split())
    if len(ta) >= 4 and len(tb) >= 4:
        jac = len(ta & tb) / len(ta | tb)
        if jac >= 0.6:
            return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


_kw_cache = {}


def _kw_re(k):
    if k not in _kw_cache:
        _kw_cache[k] = re.compile(r"(?<!\w)" + re.escape(k.lower()) + r"(?!\w)")
    return _kw_cache[k]


def as_groups(v):
    """Chấp nhận ['a','b'] (1 nhóm) hoặc [['a','b'],['c']] (nhiều nhóm)."""
    if not v:
        return []
    if isinstance(v, str):
        return [[v]]
    if isinstance(v[0], str):
        return [list(v)]
    return [list(g) for g in v]


def matches_filter(text, flt):
    """flt = [[nhóm OR], [nhóm OR]]: mỗi nhóm phải có ít nhất 1 từ khớp (nguyên từ)."""
    groups = as_groups(flt)
    if not groups:
        return True
    low = text.lower()
    return all(any(_kw_re(k).search(low) for k in group) for group in groups)


def is_junk_title(t):
    return len(t) < 12 or bool(re.search(r"\b(Archives?|Articles)$", t))


# ---------------------------------------------------------------- lấy tin
def http_get(url):
    r = requests.get(url, headers={"User-Agent": UA, "Accept": "*/*"}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.content


def entry_time(e):
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        tp = e.get(key)
        if tp:
            try:
                return datetime(*tp[:6], tzinfo=timezone.utc).astimezone(VN)
            except Exception:
                pass
    return None


def google_news_url(src):
    q = "site:" + src["domain"]
    for group in as_groups(src.get("q")):
        q += " (" + " OR ".join(('"%s"' % k) if " " in k else k for k in group) + ")"
    q += " when:3d"
    if src.get("lang") == "vi":
        loc = "hl=vi&gl=VN&ceid=VN:vi"
    else:
        loc = "hl=en-US&gl=US&ceid=US:en"
    return "https://news.google.com/rss/search?q=" + quote_plus(q) + "&" + loc


def parse_feed(url, src, google=False):
    content = http_get(url)
    feed = feedparser.parse(content)
    if feed.bozo and not feed.entries:
        raise ValueError("feed lỗi")
    items = []
    for e in feed.entries:
        title = clean_text(e.get("title", ""), 300)
        link = e.get("link", "")
        when = entry_time(e)
        if not title or not link or not when:
            continue
        summary = clean_text(e.get("summary", "") or e.get("description", ""), 400)
        if google:
            # Google News gắn thêm " - Tên báo" vào cuối tiêu đề, và phần tóm tắt chỉ lặp lại tiêu đề
            title = re.sub(r"\s+[-–|]\s+[^-–|]{2,60}$", "", title).strip()
            summary = ""
        if is_junk_title(title):
            continue
        if (not google) and summary:
            nt, ns = norm_title(title), norm_title(summary)
            if ns.startswith(nt) and len(ns) < len(nt) + 25:
                summary = ""
        items.append({
            "title": title,
            "summary": summary,
            "link": link,
            "source": src["name"],
            "lang": src.get("lang", "en"),
            "time": when,
            "via_google": google,
            "image": "" if google else highlights.good_image(highlights.rss_image(e)),
        })
    return items


def fetch_source(src, window):
    start, end = window
    flt = src.get("filter") or src.get("q")      # từ khóa trong "q" cũng dùng để lọc đúng chủ đề

    def in_window(it):
        if not (start <= it["time"] < end):
            return False
        return matches_filter(it["title"] + " " + it["summary"], flt)

    found, err = [], None
    if src.get("rss"):
        try:
            found = [i for i in parse_feed(src["rss"], src) if in_window(i)]
        except Exception as ex:
            err = str(ex)
    # Không có RSS, RSS hỏng hoặc quá ít tin trong khung giờ -> dùng thêm Google News RSS (lọc đúng tên miền)
    if len(found) < 3:
        try:
            more = [i for i in parse_feed(google_news_url(src), src, google=True) if in_window(i)]
            found += more
            err = None if (found or not src.get("rss")) else err
        except Exception as ex:
            if not found:
                err = (err + " | " if err else "") + str(ex)
    found.sort(key=lambda i: i["time"], reverse=True)
    return found[:MAX_PER_SOURCE], (err if not found else None)


# ---------------------------------------------------------------- dịch
_trans_lock = threading.Lock()
try:
    with open(TRANS_FILE, "r", encoding="utf-8") as _f:
        _trans_cache = json.load(_f)
except Exception:
    _trans_cache = {}


_engine_block = {}          # tên công cụ dịch -> thời điểm được dùng lại (khi bị chặn/lỗi thì nghỉ một lúc)
_ENGINE_ORDER = ["google", "sogou", "bing"]
_engine_slots = threading.Semaphore(3)      # tối đa 3 lệnh dịch chạy cùng lúc (nhiều hơn dễ bị chặn)


def _run_engine(name, text):
    if name == "google":
        return GoogleTranslator(source="auto", target="vi").translate(text)
    import translators as ts
    return ts.translate_text(text, translator=name, from_language="auto", to_language="vi", timeout=20)


def _translate_chain(text, expected_lines):
    """Thử lần lượt Google -> Sogou -> Bing.
    Trả về (kết quả, 'ok') | (kết quả sai số dòng, 'lech') | (None, 'loi').
    Công cụ bị chặn/lỗi thì nghỉ một lúc rồi mới dùng lại."""
    got_wrong = None
    for name in _ENGINE_ORDER:
        if time.time() < _engine_block.get(name, 0):
            continue
        out, err = None, None
        for attempt in range(2):                 # lỗi thoáng qua thì thử lại 1 lần
            try:
                with _engine_slots:
                    out = _run_engine(name, text)
                err = None
                break
            except Exception as ex:
                err = ex
                if "TooManyRequests" in repr(ex) or "429" in str(ex):
                    break
                time.sleep(0.7)
        if err is not None:
            if "TooManyRequests" in repr(err) or "429" in str(err):
                _engine_block[name] = time.time() + 600      # bị chặn tốc độ: nghỉ hẳn 10 phút
            continue                                           # lỗi do nội dung lô: không khóa công cụ, để chia nhỏ lô thử lại
        if out and len(out.split("\n")) == expected_lines:
            return out, "ok"
        got_wrong = out or got_wrong
        if got_wrong:
            return None, "lech"          # dịch được nhưng lệch dòng -> để bên ngoài chia nhỏ lô rồi thử lại
    return None, "loi"


def _mm(text):
    """Dịch dự phòng cuối cùng bằng MyMemory (hạn mức nhỏ) - chỉ dùng cho tiêu đề tiếng Anh."""
    try:
        from deep_translator import MyMemoryTranslator
        out = MyMemoryTranslator(source="en-GB", target="vi-VN").translate(text[:480])
        if out and "MYMEMORY WARNING" not in out.upper():
            return out
    except Exception:
        pass
    return None


def translate_many(texts, fallback=False):
    """Dịch nhiều đoạn (mỗi đoạn 1 dòng) sang tiếng Việt: gom thành các lô lớn, dịch song song 4 luồng.
    Kết quả được nhớ lại trong cache/_dich.json nên đoạn nào đã dịch rồi sẽ không dịch lại."""
    texts = [re.sub(r"\s+", " ", t)[:400] for t in texts if t]
    # Ưu tiên bộ dịch nội bộ VinAI chạy ngay trên máy (dịch cả câu, không cần mạng, không bị chặn)
    if local_mt.available():
        with _trans_lock:
            todo0 = [t for t in dict.fromkeys(texts) if t not in _trans_cache]
        if todo0:
            outs = local_mt.translate_lines(todo0)
            with _trans_lock:
                for t, o in zip(todo0, outs):
                    if o:
                        _trans_cache[t] = o
    for round_no in range(4):                    # chỗ nào bộ nội bộ không dịch được thì dùng Google/Sogou/Bing                    # đoạn nào còn sót thì thử lại (tối đa 4 vòng)
        with _trans_lock:
            todo = [t for t in dict.fromkeys(texts) if t not in _trans_cache]
        if not todo:
            return
        if round_no:
            time.sleep(4)
        _translate_round(todo, fallback and round_no == 3)


def _translate_round(todo, fallback):
    chunks, cur, size = [], [], 0
    for t in todo:
        if cur and (size + len(t) > 3500 or len(cur) >= 30):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(t)
        size += len(t) + 1
    if cur:
        chunks.append(cur)

    fail_budget = [40]

    def work(ch):
        out, state = _translate_chain("\n".join(ch), len(ch))
        if state == "ok":
            parts = out.split("\n")
            with _trans_lock:
                for src_t, vi in zip(ch, parts):
                    if vi.strip():
                        _trans_cache[src_t] = vi.strip()
            return
        if state == "lech" and len(ch) > 1:      # lô bị lệch dòng -> chia đôi rồi thử lại
            mid = len(ch) // 2
            work(ch[:mid])
            work(ch[mid:])
        elif state == "loi" and len(ch) > 1:     # có câu làm công cụ dịch lỗi -> chia đôi để cô lập câu đó
            if fail_budget[0] > 0:               # (giới hạn số lần chia để không chờ lâu nếu mất mạng)
                fail_budget[0] -= 1
                mid = len(ch) // 2
                work(ch[:mid])
                work(ch[mid:])
        elif fallback:
            vi = _mm(ch[0])
            if vi:
                with _trans_lock:
                    _trans_cache[ch[0]] = vi

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(work, chunks))


def tr_get(text):
    t = re.sub(r"\s+", " ", text or "")[:400]
    with _trans_lock:
        return _trans_cache.get(t)


def save_trans_cache():
    try:
        with _trans_lock:
            if len(_trans_cache) > 20000:       # giữ file nhỏ gọn
                for k in list(_trans_cache)[:5000]:
                    _trans_cache.pop(k, None)
            data = json.dumps(_trans_cache, ensure_ascii=False)
        with open(TRANS_FILE, "w", encoding="utf-8") as f:
            f.write(data)
    except Exception:
        pass


# ---------------------------------------------------------------- loại trùng
def dedupe(items, title_key):
    """Gộp các bài quá giống nhau; bài giữ lại ghi nhận thêm 'also' (các báo khác cũng đưa tin)."""
    ordered = sorted(items, key=lambda i: (0 if i.get("summary") else 1, i["time"]))
    kept = []
    for it in ordered:
        n = norm_title(it[title_key])
        it["_n"] = n
        dup = None
        for k in kept:
            if similar(n, k["_n"]):
                dup = k
                break
        if dup is None:
            it.setdefault("also", [])
            kept.append(it)
        else:
            if not dup.get("image") and it.get("image"):
                dup["image"] = it["image"]
            if it["source"] != dup["source"] and it["source"] not in [a["source"] for a in dup["also"]]:
                dup["also"].append({"source": it["source"], "link": it["link"]})
            for a in it.get("also", []):
                if a["source"] != dup["source"] and a["source"] not in [x["source"] for x in dup["also"]]:
                    dup["also"].append(a)
    for k in kept:
        k.pop("_n", None)
    return kept


def first_sentences(text, limit=170):
    if not text:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    m = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if m > 60:
        return cut[:m + 1]
    return cut.rsplit(" ", 1)[0] + "…"


def rank_overview(articles):
    """Tóm tắt tổng quan: ưu tiên tin được nhiều báo cùng đưa, rồi đến tin mới nhất."""
    ranked = sorted(range(len(articles)),
                    key=lambda i: (len(articles[i]["also"]), articles[i]["time"]), reverse=True)
    return ranked[:OVERVIEW_COUNT]


# ---------------------------------------------------------------- quét một chủ đề
def scan_topic(tid, mode, progress_cb=None):
    topic = TOPICS[tid]
    window = time_window(mode)
    srcs = topic["sources"]
    ok, failed, items = 0, [], []

    def work(src):
        try:
            return src, fetch_source(src, window)
        except Exception as ex:
            return src, ([], str(ex))

    with ThreadPoolExecutor(max_workers=10) as ex:
        for i, (src, (found, err)) in enumerate(ex.map(work, srcs), 1):
            if found:
                ok += 1
                items.extend(found)
            elif err:
                failed.append(src["name"])
            else:
                ok += 1        # kết nối được nhưng hôm đó không có bài
            if progress_cb:
                progress_cb(i, len(srcs), src["name"])

    n_before = len(items)
    items = [i for i in items if relevance.keep(tid, i["title"], i["summary"], i["source"])]     # loại tin lạc chủ đề
    dropped = n_before - len(items)
    items = dedupe(items, "title")
    items.sort(key=lambda i: i["time"], reverse=True)
    items = items[:MAX_PER_TOPIC + 20]
    for it in items:                       # rút gọn tóm tắt TRƯỚC khi dịch để dịch ít chữ hơn, nhanh hơn
        it["summary"] = first_sentences(it["summary"], 260)

    # Dịch các bài tiếng nước ngoài sang tiếng Việt (gom lô lớn, dịch song song, nhớ lại để khỏi dịch lại)
    foreign = [i for i in items if i["lang"] != "vi"]
    translate_many([i["title"] for i in foreign] + [i["summary"] for i in foreign if i["summary"]], fallback=True)
    save_trans_cache()
    for it in items:
        if it["lang"] == "vi":
            it["title_vi"], it["summary_vi"], it["translated"] = it["title"], it["summary"], True
        else:
            t_vi = tr_get(it["title"])
            s_vi = tr_get(it["summary"]) if it["summary"] else ""
            it["title_vi"] = t_vi or it["title"]
            it["summary_vi"] = s_vi or it["summary"]
            it["translated"] = bool(t_vi) and (not it["summary"] or bool(s_vi))

    # Lọc trùng lần 2 trên tiêu đề tiếng Việt (bắt các bài cùng sự kiện giữa báo Anh và báo Việt)
    items = dedupe(items, "title_vi")
    items.sort(key=lambda i: i["time"], reverse=True)
    items = items[:MAX_PER_TOPIC]

    articles = []
    for it in items:
        articles.append({
            "title": it["title"],
            "title_vi": it["title_vi"],
            "summary": first_sentences(it["summary"], 260),
            "summary_vi": first_sentences(it["summary_vi"], 260),
            "source": it["source"],
            "lang": it["lang"],
            "time": it["time"].isoformat(),
            "link": it["link"],
            "also": it.get("also", []),
            "translated": it["translated"],
            "image": it.get("image", ""),
        })

    overview = rank_overview(articles)

    start, end = window
    return {
        "id": tid,
        "name": topic["name"],
        "group": topic["group"],
        "mode": mode,
        "mode_label": MODES[mode],
        "window": [start.isoformat(), end.isoformat()],
        "generated_at": now_vn().isoformat(),
        "sources_total": len(srcs),
        "sources_ok": ok,
        "sources_failed": failed,
        "overview": overview,
        "articles": articles,
        "dropped": dropped,
        "mt": MT_TAG,
    }


# ---------------------------------------------------------------- bộ nhớ tạm theo ngày
def cache_path(tid, mode):
    return os.path.join(CACHE_DIR, f"{now_vn():%Y-%m-%d}_{mode}_{tid}.json")


def poorly_translated(data):
    foreign = [a for a in data["articles"] if a["lang"] != "vi"]
    bad = [a for a in foreign if not a["translated"]]
    return bool(foreign) and len(bad) > 0.3 * len(foreign)


def cache_load(tid, mode):
    p = cache_path(tid, mode)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if poorly_translated(data):                          # dịch dở thì coi như chưa có, quét lại
                return None
            if local_mt.available() and data.get("mt") != MT_TAG:   # bản cũ dịch bằng Google/Sogou -> nâng cấp lên VinAI
                return None
            kept = relevance.filter_articles(tid, data["articles"])  # áp bộ lọc đúng chủ đề cả cho bộ nhớ tạm cũ
            if len(kept) != len(data["articles"]):
                data["dropped"] = data.get("dropped", 0) + len(data["articles"]) - len(kept)
                data["articles"] = kept
                data["overview"] = rank_overview(kept)
            return data
        except Exception:
            return None
    return None


def cache_save(data):
    # chỉ lưu nếu thực sự có kết quả; nếu dịch lỗi nhiều thì không lưu để lần sau thử lại
    if poorly_translated(data):
        return
    if data["articles"] or data["sources_ok"] > 0:
        with open(cache_path(data["id"], data["mode"]), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)


# ---------------------------------------------------------------- công việc quét nền
JOBS = {}
JOBS_LOCK = threading.Lock()
TOPIC_LOCKS = {(t, m): threading.Lock() for t in TOPICS for m in MODES}


def start_prefetch(mode="yesterday"):
    """'Trợ lý' chạy ngầm: tự quét + dịch sẵn toàn bộ 30 chủ đề để bạn mở lên là có tin ngay."""
    JOBS["auto"] = {"id": "auto", "topics": sorted(TOPICS), "mode": mode, "force": False,
                    "status": "running", "done": 0, "total": len(TOPICS), "current": "",
                    "results": {}, "order": []}
    t = threading.Thread(target=run_job, args=("auto",), daemon=True)
    t.start()
    return t


def run_job(job_id):
    job = JOBS[job_id]
    mode = job["mode"]
    active = []

    def finish(tid, data):
        with JOBS_LOCK:
            job["results"][tid] = data
            job["order"].append(tid)
            job["done"] += 1

    def one(tid):
        name = TOPICS[tid]["name"]
        with JOBS_LOCK:
            active.append(name)
            job["current"] = " · ".join(active[-3:])
        try:
            with TOPIC_LOCKS[(tid, mode)]:               # tránh quét trùng nếu đang chuẩn bị sẵn ở nền
                data = None if job["force"] else cache_load(tid, mode)
                if data:
                    data["from_cache"] = True
                else:
                    data = scan_topic(tid, mode)
                    data["from_cache"] = False
                    cache_save(data)
        except Exception as ex:
            data = {"id": tid, "name": name, "group": TOPICS[tid]["group"], "mode": mode,
                    "mode_label": MODES[mode], "articles": [], "overview": [], "sources_total": 0,
                    "sources_ok": 0, "sources_failed": [], "error": str(ex),
                    "generated_at": now_vn().isoformat(), "window": [], "from_cache": False}
        with JOBS_LOCK:
            if name in active:
                active.remove(name)
            job["current"] = " · ".join(active[-3:])
        finish(tid, data)

    # 1) Chủ đề đã có trong bộ nhớ tạm hiện ra ngay lập tức
    todo = []
    for tid in job["topics"]:
        data = None if job["force"] else cache_load(tid, mode)
        if data:
            data["from_cache"] = True
            finish(tid, data)
        else:
            todo.append(tid)
    # 2) Các chủ đề còn lại quét cùng lúc 3 chủ đề một để nhanh hơn
    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(one, todo))
    job["status"] = "done"
    job["current"] = ""


# ---------------------------------------------------------------- bảo vệ: chỉ nhận truy cập từ chính máy này
@app.before_request
def only_local():
    host = (request.host or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost"):
        abort(403)


# ---------------------------------------------------------------- các trang & API
@app.route("/")
def index():
    return render_template("index.html", favicon=FAVICON)


@app.route("/api/topics")
def api_topics():
    groups = []
    for g in SOURCES["groups"]:
        groups.append({"id": g["id"], "name": g["name"],
                       "topics": [{"id": t["id"], "name": t["name"], "n": len(t["sources"])} for t in g["topics"]]})
    return jsonify({"groups": groups, "modes": MODES, "today": f"{now_vn():%d/%m/%Y}"})


@app.route("/api/cached")
def api_cached():
    mode = request.args.get("mode", "yesterday")
    return jsonify([tid for tid in TOPICS if cache_load(tid, mode)])


@app.route("/api/scan", methods=["POST"])
def api_scan():
    body = request.get_json(force=True, silent=True) or {}
    mode = body.get("mode", "yesterday")
    if mode not in MODES:
        mode = "yesterday"
    ids = [int(t) for t in body.get("topics", []) if int(t) in TOPICS]
    if not ids:
        return jsonify({"error": "Bạn chưa chọn chủ đề nào."}), 400
    job_id = uuid.uuid4().hex[:10]
    JOBS[job_id] = {"id": job_id, "topics": ids, "mode": mode, "force": bool(body.get("force")),
                    "status": "running", "done": 0, "total": len(ids), "current": "",
                    "results": {}, "order": []}
    threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
    return jsonify({"job": job_id})


@app.route("/api/job/<job_id>")
def api_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "không tìm thấy"}), 404
    have = int(request.args.get("have", 0))
    with JOBS_LOCK:
        new = [job["results"][t] for t in job["order"][have:]]
    return jsonify({"status": job["status"], "done": job["done"], "total": job["total"],
                    "current": job["current"], "new": new})


@app.route("/api/prefetch")
def api_prefetch():
    job = JOBS.get("auto")
    if not job:
        return jsonify({"status": "none", "done": 0, "total": 0})
    return jsonify({"status": job["status"], "done": job["done"], "total": job["total"],
                    "device": local_mt._state.get("device", "")})


@app.route("/api/favorites", methods=["GET", "POST"])
def api_favorites():
    if request.method == "POST":
        body = request.get_json(force=True, silent=True) or {}
        ids = [int(t) for t in body.get("topics", []) if int(t) in TOPICS]
        with open(FAV_FILE, "w", encoding="utf-8") as f:
            json.dump({"topics": ids}, f, ensure_ascii=False)
        return jsonify({"ok": True, "n": len(ids)})
    if os.path.exists(FAV_FILE):
        try:
            with open(FAV_FILE, "r", encoding="utf-8") as f:
                return jsonify(json.load(f))
        except Exception:
            pass
    return jsonify({"topics": []})


GROUP_STYLE = [("🏛️", "Chính trị & Pháp luật"), ("💹", "Tài chính & Đầu tư"), ("🏗️", "Xây dựng & BĐS"),
               ("💻", "Công nghệ & AI"), ("⚡", "Năng lượng & Đời sống")]


def load_topics_for_page(mode, ids=None):
    """Đọc các chủ đề đã có trong bộ nhớ tạm (theo thứ tự số) và gắn giờ đăng dạng dễ đọc."""
    topics = []
    for tid in sorted(ids if ids is not None else TOPICS):
        if tid not in TOPICS:
            continue
        d = cache_load(tid, mode)
        if d:
            for a in d["articles"]:
                try:
                    a["hm"] = datetime.fromisoformat(a["time"]).strftime("%H:%M %d/%m")
                except Exception:
                    a["hm"] = ""
            topics.append(d)
    try:
        events.merge_events(topics)       # gộp tin cùng sự kiện do nhiều báo / nhiều chủ đề đăng (chỉ giữ một bản)
    except Exception as ex:
        print(" Không gộp được tin cùng sự kiện:", ex)
    return topics


def render_ban_tin(topics, mode, archive=None):
    """Dựng trang bản tin (giao diện kiểu blog: nền trắng, chữ có chân, cột nội dung + thanh bên)."""
    groups, gid_of = [], {}
    for gi, g in enumerate(SOURCES["groups"]):
        present = [t for t in topics if t["group"] == g["name"]]
        if present:
            emoji, short = GROUP_STYLE[gi] if gi < len(GROUP_STYLE) else ("", g["name"])
            gid_of[g["name"]] = gi + 1
            groups.append({"id": gi + 1, "name": g["name"], "emoji": emoji, "short": short,
                           "n_articles": sum(len(t["articles"]) for t in present),
                           "topics": [{"id": t["id"], "name": t["name"], "n": len(t["articles"])} for t in present]})
    for t in topics:                      # xếp 3 tầng cho từng chủ đề: cần nhớ (5) -> đáng chú ý (10) -> tin khác
        scored = []
        for a in t["articles"]:
            sc, a["lv"] = highlights.analyse(a)
            scored.append((sc, a["time"], a))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        ranked = [x[2] for x in scored]
        t["must"], t["notable"] = ranked[:5], ranked[5:15]
        t["rest"] = sorted(ranked[15:], key=lambda a: a["time"], reverse=True)
        words = sum(len((a.get("title_vi", "") + " " + a.get("summary_vi", "")).split()) for a in t["must"])
        t["read_min"] = max(1, round(words / 110))
    try:
        hero, hl = highlights.build_highlights(topics, [g["name"] for g in groups], UA,
                                               os.path.join(CACHE_DIR, "_anh.json"))
    except Exception as ex:                      # lỗi chọn tin nổi bật thì vẫn dựng trang bình thường
        print(" Không chọn được tin nổi bật:", ex)
        hero, hl = None, {}
    for g in groups:
        g["highlights"] = hl.get(g["name"], [])
    news_date = f"{now_vn():%d/%m/%Y}"
    try:
        if mode == "yesterday":
            news_date = f"{datetime.fromisoformat(topics[0]['window'][0]):%d/%m/%Y}"
    except Exception:
        pass
    n_sources = len({s["name"] for t in topics for s in TOPICS[t["id"]]["sources"]})
    return render_template("ban_tin.html", topics=topics, groups=groups, news_date=news_date, hero=hero, gid_of=gid_of,
                           favicon=FAVICON,
                           n_sources=n_sources, archive=archive, generated=f"{now_vn():%H:%M %d/%m/%Y}")


KEEP_DAYS = 30           # tin cũ hơn số ngày này sẽ tự xóa (tin bạn bấm "Lưu" nằm riêng nên không bị xóa)


def cleanup_old(out_dir=None, keep_days=KEEP_DAYS):
    """Xóa trang lưu trữ (YYYY-MM-DD.html) và bộ nhớ tạm theo ngày cũ hơn keep_days ngày. Chỉ đụng tới đúng các file này."""
    cutoff = f"{now_vn() - timedelta(days=keep_days):%Y-%m-%d}"
    targets = [(CACHE_DIR, re.compile(r"^(\d{4}-\d\d-\d\d)_.+\.json$"))]
    if out_dir and os.path.isdir(out_dir):
        targets.append((out_dir, re.compile(r"^(\d{4}-\d\d-\d\d)\.html$")))
    removed = 0
    for folder, rx in targets:
        for n in os.listdir(folder):
            m = rx.match(n)
            if m and m.group(1) < cutoff:
                try:
                    os.remove(os.path.join(folder, n))
                    removed += 1
                except OSError:
                    pass
    if removed:
        print(f" Đã xóa {removed} file tin cũ hơn {keep_days} ngày.")
    return removed


def build_site(out_dir, mode="yesterday"):
    """Dựng trang web tĩnh (dùng cho bot GitHub): index.html = bản tin mới nhất, YYYY-MM-DD.html = lưu trữ theo ngày."""
    os.makedirs(out_dir, exist_ok=True)
    cleanup_old(out_dir)
    topics = load_topics_for_page(mode)
    if not topics:
        print(" Không có dữ liệu để dựng trang.")
        return None
    day = f"{now_vn():%Y-%m-%d}"
    existing = {n[:-5] for n in os.listdir(out_dir) if re.fullmatch(r"\d{4}-\d\d-\d\d\.html", n)}
    days = sorted(existing | {day}, reverse=True)
    with app.app_context():
        html = render_ban_tin(topics, mode, archive=days[:7])
    for name in (f"{day}.html", "index.html"):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(html)
    if os.path.isdir(ASSETS_DIR):                      # logo + biểu tượng (iPhone dùng khi thêm vào Màn hình chính)
        import shutil
        for n in ("logo.png", "logo.svg", "logo-ngang.png", "apple-touch-icon.png", "favicon.png"):
            if os.path.exists(os.path.join(ASSETS_DIR, n)):
                shutil.copyfile(os.path.join(ASSETS_DIR, n), os.path.join(out_dir, n))
    li = "".join(f'<li><a href="{d}.html">{d[8:]}/{d[5:7]}/{d[:4]}</a></li>' for d in days)
    with open(os.path.join(out_dir, "luu-tru.html"), "w", encoding="utf-8") as f:
        f.write('<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Lưu trữ bản tin</title>'
                '<link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600&family=Newsreader:opsz,wght@6..72,700&display=swap" rel="stylesheet">'
                '<style>:root{--bg:#faf8f4;--ink:#16181d;--mute:#666a74;--line:#e6e2d9;--card:#fff}'
                '@media (prefers-color-scheme:dark){:root{--bg:#121316;--ink:#f2f2ee;--mute:#9da1ab;--line:#2d3037;--card:#1b1d22}}'
                'body{margin:0;background:var(--bg);font:16px/1.65 "Be Vietnam Pro",system-ui,sans-serif;color:var(--ink)}'
                '.w{max-width:640px;margin:0 auto;padding:56px 20px}'
                'h1{font:700 clamp(32px,6vw,44px)/1.1 Newsreader,Georgia,serif;letter-spacing:-.01em;margin:0 0 18px}'
                'a{color:inherit;text-decoration:none}.back{display:inline-block;margin:0 0 22px;color:var(--mute);border-bottom:1px solid var(--line)}.back:hover{color:var(--ink)}'
                'ul{list-style:none;margin:0;padding:0}li a{display:block;margin:0 0 8px;padding:13px 18px;background:var(--card);border:1px solid var(--line);border-radius:12px;font-weight:500}'
                'li a:hover{border-color:var(--ink)}p.n{color:var(--mute);font-size:13px;margin-top:22px}</style></head><body><div class="w"><h1>Lưu trữ bản tin</h1>'
                f'<a class="back" href="index.html">← Bản tin mới nhất</a><ul>{li}</ul>'
                f'<p class="n">Tin cũ hơn {KEEP_DAYS} ngày được tự xóa. Tin bạn đã bấm “Lưu” thì được giữ lại.</p></div></body></html>')
    print(f" Đã dựng trang: {out_dir} ({len(topics)} chủ đề)")
    return day


@app.route("/api/export", methods=["POST"])
def api_export():
    body = request.get_json(force=True, silent=True) or {}
    mode = body.get("mode", "yesterday")
    if mode not in MODES:
        mode = "yesterday"
    ids = []
    for t in body.get("topics", []):
        try:
            ids.append(int(t))
        except (TypeError, ValueError):
            pass
    topics = load_topics_for_page(mode, ids)
    if not topics:
        return jsonify({"error": "Chưa có bản tin nào để xuất. Hãy bấm cập nhật tin trước."}), 400
    html = render_ban_tin(topics, mode)
    base = f"BanTin_{now_vn():%Y-%m-%d_%H%M%S}_{mode}"
    name, n = base + ".html", 1
    while os.path.exists(os.path.join(EXPORT_DIR, name)):      # không bao giờ ghi đè file cũ
        n += 1
        name = f"{base}_{n}.html"
    path = os.path.join(EXPORT_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return jsonify({"ok": True, "name": name, "path": path, "url": "/exports/" + name})


@app.route("/exports/<path:name>")
def serve_export(name):
    return send_from_directory(EXPORT_DIR, name)


@app.route("/api/open_exports", methods=["POST"])
def api_open_exports():
    try:
        os.startfile(EXPORT_DIR)
        return jsonify({"ok": True})
    except Exception as ex:
        return jsonify({"error": str(ex)}), 500


@app.route("/api/shutdown", methods=["POST"])
def api_shutdown():
    threading.Timer(0.6, lambda: os._exit(0)).start()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- khởi động
def port_in_use():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def warm_up_translators():
    """Nạp sẵn bộ dịch dự phòng ngay khi khởi động (tránh lỗi khi nhiều luồng nạp cùng lúc)."""
    try:
        _run_engine("sogou", "hello")
    except Exception:
        pass


if __name__ == "__main__":
    print("=" * 60)
    print(" BẢNG TIN ĐANG CHẠY tại  http://127.0.0.1:5000")
    print(" - Trình duyệt Chrome sẽ tự mở. Nếu không, hãy gõ địa chỉ trên vào Chrome.")
    print(" - ĐỪNG ĐÓNG cửa sổ đen này khi đang xem tin.")
    print(" - Xem xong: đóng cửa sổ đen này (hoặc bấm đúp Tat_Bang_Tin.bat).")
    print("=" * 60)
    if port_in_use():
        print("\n Bảng tin đã được mở sẵn từ trước rồi. Bạn chỉ cần dùng tab Chrome đang có.")
        sys.exit(0)
    if "--prefetch-only" in sys.argv:
        # Chế độ tự động (lịch hằng ngày / bot): quét + dịch sẵn 30 chủ đề rồi thoát, không mở web.
        print(" Đang quét và dịch sẵn 30 chủ đề…", flush=True)
        start_prefetch().join()
        print(" Xong. Kết quả đã lưu trong thư mục cache.", flush=True)
        if "--site" in sys.argv:                  # bot GitHub: dựng thêm trang web tĩnh để đăng
            site_dir = os.environ.get("SITE_DIR") or "site"
            build_site(site_dir if os.path.isabs(site_dir) else os.path.join(BASE, site_dir))
        sys.exit(0)
    cleanup_old()
    warm_up_translators()
    start_prefetch()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
