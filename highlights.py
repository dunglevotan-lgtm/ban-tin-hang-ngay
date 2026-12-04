# -*- coding: utf-8 -*-
"""
Chọn "tin nổi bật" cho trang chủ và tìm ảnh minh họa. Không dùng AI, không tốn token:
  - Điểm nổi bật = số báo cùng đưa tin (tin được nhiều báo đưa thì quan trọng) + từ khóa nghiêm trọng/đặc biệt
    trong tiêu đề (khẩn cấp, thiệt hại, khủng hoảng, kỷ lục, ...).
  - Ảnh lấy từ RSS (nếu báo có kèm), nếu không có thì đọc ảnh đại diện (og:image) của bài viết.
"""
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests

# ---- từ khóa: NGHIÊM TRỌNG (thiên tai, tai nạn, sụp đổ, chiến sự...) ----
SEVERE = [
    "khẩn cấp", "tử vong", "thiệt mạng", "sập", "sụp đổ", "khủng hoảng", "phá sản", "vỡ nợ",
    "chiến sự", "tấn công", "động đất", "bão lớn", "siêu bão", "lũ quét", "sạt lở", "cháy lớn", "nổ lớn",
    "đình chỉ", "khởi tố", "bắt giữ", "bê bối", "rò rỉ dữ liệu", "tin tặc", "sự cố",
    "emergency", "killed", "dead", "death", "collapse", "crisis", "bankrupt", "default", "war",
    "attack", "earthquake", "hurricane", "outage", "breach", "hack", "indicted", "arrested", "recall",
]
# ---- từ khóa: ĐẶC BIỆT (kỷ lục, bước ngoặt, biến động mạnh...) ----
SPECIAL = [
    "kỷ lục", "lịch sử", "chưa từng có", "bước ngoặt", "đột phá", "lao dốc", "giảm sâu", "tăng vọt", "tăng mạnh",
    "giảm mạnh", "cấm vận", "trừng phạt", "thuế quan", "cảnh báo", "hạ lãi suất", "tăng lãi suất", "đại gia",
    "record", "historic", "unprecedented", "breakthrough", "plunge", "surge", "soar", "sanction", "tariff",
    "ban", "warns", "warning", "lawsuit", "launches", "unveils",
]


def _rx(words):
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.I)


_SEVERE_RX, _SPECIAL_RX = _rx(SEVERE), _rx(SPECIAL)


def analyse(a):
    """Trả về (điểm, mức): mức = 'nghiem-trong' | 'dac-biet' | ''."""
    text = f"{a.get('title_vi', '')} {a.get('title', '')}"
    sev = len(set(m.group(0).lower() for m in _SEVERE_RX.finditer(text)))
    spe = len(set(m.group(0).lower() for m in _SPECIAL_RX.finditer(text)))
    also = len(a.get("also") or [])
    score = 4 * min(also, 5) + 2 * min(sev, 2) + min(spe, 2) + (1 if a.get("summary_vi") else 0)
    # Chỉ gắn nhãn "Nghiêm trọng" khi có từ khóa nặng VÀ có ít nhất một báo khác cùng đưa tin
    # (một báo dùng chữ "thảm họa" theo nghĩa bóng thì không đủ để coi là nghiêm trọng).
    if sev and also >= 1:
        level = "nghiem-trong"
    elif also >= 2 or sev >= 2 or (spe and also >= 1):
        level = "dac-biet"
    else:
        level = ""
    return score, level


# ---------------------------------------------------------------- ảnh
def rss_image(e):
    """Lấy ảnh kèm theo trong một mục RSS (nếu có)."""
    try:
        for key in ("media_content", "media_thumbnail"):
            for m in e.get(key) or []:
                u, typ = m.get("url"), (m.get("type") or m.get("medium") or "image")
                if u and "video" not in typ:
                    return u
        for l in e.get("links") or []:
            if l.get("rel") == "enclosure" and "image" in (l.get("type") or "") and l.get("href"):
                return l["href"]
        html = (e.get("summary") or e.get("description") or "")
        for c in e.get("content") or []:
            html += " " + (c.get("value") or "")
        m = re.search(r"""<img[^>]+src=["']([^"']+)""", html, re.I)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


_ATTR = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def og_image(url, ua, timeout=8):
    """Đọc ảnh đại diện (og:image) của trang bài viết. Không có thì trả về chuỗi rỗng."""
    if not url or "news.google.com" in url:
        return ""
    try:
        r = requests.get(url, headers={"User-Agent": ua, "Accept": "text/html,*/*"}, timeout=timeout, stream=True)
        r.raise_for_status()
        buf = b""
        for part in r.iter_content(16384):
            buf += part
            if len(buf) > 350000 or b"</head>" in buf.lower():
                break
        r.close()
        html = buf.decode("utf-8", "ignore")
    except Exception:
        return ""
    for tag in re.findall(r"<meta\b[^>]*>", html, re.I):
        attrs = {k.lower(): (v1 or v2) for k, v1, v2 in _ATTR.findall(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src") and attrs.get("content"):
            return good_image(urljoin(url, attrs["content"].strip()))
    return ""


def good_image(u):
    if not u or not u.lower().startswith(("http://", "https://")):
        return ""
    low = u.lower().split("?")[0]
    if low.endswith((".svg", ".ico", ".gif")) or any(w in low for w in ("logo", "favicon", "default-image", "placeholder")):
        return ""
    return u


_lock = threading.Lock()


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ---------------------------------------------------------------- chọn tin nổi bật
def build_highlights(topics, group_names, ua, cache_file, per_group=4, cand=8, fetch=True):
    """Trả về (hero, {tên nhóm: [thẻ tin, ...]}). Mỗi thẻ là dict gồm tiêu đề, tóm tắt, ảnh, nguồn, mức độ..."""
    pool = {}
    for t in topics:
        for a in t["articles"]:
            sc, level = analyse(a)
            pool.setdefault(t["group"], []).append({"tid": t["id"], "tname": t["name"], "a": a, "base": sc, "level": level})
    cands = []
    for g in pool:
        pool[g].sort(key=lambda c: (c["base"], c["a"]["time"]), reverse=True)
        pool[g] = pool[g][:cand]
        cands += pool[g]

    cache = _load(cache_file)
    need = [c for c in cands if not c["a"].get("image") and c["a"]["link"] not in cache]
    if fetch and need:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for c, img in zip(need, ex.map(lambda c: og_image(c["a"]["link"], ua), need)):
                cache[c["a"]["link"]] = img
        with _lock:
            if len(cache) > 3000:                      # giữ file gọn: bỏ bớt các bài cũ nhất
                for k in list(cache)[:1000]:
                    cache.pop(k, None)
            try:
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False)
            except Exception:
                pass

    for c in cands:
        c["image"] = good_image(c["a"].get("image") or "") or cache.get(c["a"]["link"], "")
        c["score"] = c["base"] + (2 if c["image"] else 0)

    def card(c):
        a = c["a"]
        return {"tid": c["tid"], "tname": c["tname"], "title_vi": a["title_vi"], "title": a["title"],
                "summary_vi": a.get("summary_vi", ""), "summary": a.get("summary", ""), "source": a["source"],
                "link": a["link"], "image": c["image"], "hm": a.get("hm", ""), "also": len(a.get("also") or []),
                "level": c["level"]}

    # tin nổi bật nhất toàn trang (ưu tiên có ảnh) -> hiện to ở đầu trang chủ
    with_img = [c for c in cands if c["image"]]
    hero_c = max(with_img or cands, key=lambda c: (c["score"], c["a"]["time"])) if cands else None

    out = {}
    for g in group_names:
        picked, per_topic = [], {}
        for c in sorted(pool.get(g, []), key=lambda c: (c["score"], c["a"]["time"]), reverse=True):
            if c is hero_c or per_topic.get(c["tid"], 0) >= 2:
                continue
            picked.append(card(c))
            per_topic[c["tid"]] = per_topic.get(c["tid"], 0) + 1
            if len(picked) >= per_group:
                break
        # tin có ảnh lên đầu nhóm để làm ảnh lớn
        picked.sort(key=lambda x: 0 if x["image"] else 1)
        out[g] = picked
    return (card(hero_c) if hero_c else None), out
