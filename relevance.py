# -*- coding: utf-8 -*-
"""
Bộ lọc "đúng chủ đề" (không dùng AI, không tốn token, chạy ngay trên máy / trên GitHub).

Mỗi chủ đề có 2 danh sách trong topic_rules.json:
  - positive: từ khóa cho thấy bài THUỘC chủ đề
  - negative: cụm từ cho thấy bài LẠC chủ đề (tai nạn, sạt lở, giải trí, thể thao...)
Điểm: từ khóa xuất hiện ở tiêu đề tính 2, ở phần tóm tắt tính 1.
Giữ bài khi: điểm >= 1 và (không dính từ khóa lạc chủ đề, hoặc điểm >= 3 để cứu các bài đúng chủ đề thật sự).
Chủ đề nào chưa có luật thì không lọc (an toàn).
"""
import json
import os
import re
import unicodedata

_BASE = os.path.dirname(os.path.abspath(__file__))
_RULES_FILE = os.path.join(_BASE, "topic_rules.json")

STRONG = 3          # đủ điểm này thì giữ bài dù có dính từ khóa lạc chủ đề
STRICT_MIN = 1      # nguồn "nhiễu" phải đạt ít nhất điểm này mới được giữ


def _norm(s):
    s = unicodedata.normalize("NFC", (s or "").lower())
    return re.sub(r"\s+", " ", s)


def _compile(words):
    out = []
    for w in words or []:
        w = _norm(w).strip()
        if w:
            out.append(re.compile(r"(?<![\w])" + re.escape(w) + r"(?![\w])"))
    return out


_rules = {}
_hard = []          # cụm từ luôn loại bài (giải trí, thể thao, tin người lớn...), bất kể điểm


def load_rules(path=_RULES_FILE):
    global _rules
    _rules = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return
    global _hard
    _hard = _compile(data.get("hard_negative", []))
    glob_neg = data.get("global_negative", [])
    for tid, r in (data.get("topics") or {}).items():
        neg = list(r.get("negative", []))
        if not r.get("no_global_negative"):
            neg += glob_neg
        _rules[int(tid)] = (_compile(r.get("positive")), _compile(neg), set(r.get("strict_sources", [])))


load_rules()


def score(tid, title, summary=""):
    """Trả về (điểm_đúng_chủ_đề, số_từ_lạc_chủ_đề) hoặc None nếu chủ đề chưa có luật."""
    r = _rules.get(tid)
    if not r:
        return None
    pos, neg, _strict = r
    t, s = _norm(title), _norm(summary)
    p = 0
    for rx in pos:
        if rx.search(t):
            p += 2
        elif rx.search(s):
            p += 1
    n = sum(1 for rx in neg if rx.search(t) or rx.search(s))
    return p, n


def keep(tid, title, summary="", source=None):
    """Giữ bài không?
    - Nguồn "nhiễu" (hay đăng tin lạc chủ đề, ghi trong strict_sources): bắt buộc có từ khóa đúng chủ đề.
    - Nguồn còn lại (chuyên đề, hầu hết bài đúng chủ đề): chỉ loại khi dính từ khóa lạc chủ đề.
    - Dính từ khóa lạc chủ đề mà điểm đúng chủ đề < STRONG thì loại."""
    sc = score(tid, title, summary)
    if sc is None:
        return True
    if _hard:
        t = _norm(title) + " " + _norm(summary)
        if any(rx.search(t) for rx in _hard):
            return False
    p, n = sc
    strict = _rules[tid][2]
    if (source is None or source in strict) and p < STRICT_MIN:
        return False
    if n and p < STRONG:
        return False
    return True


def filter_articles(tid, articles, title_key="title", summary_key="summary"):
    return [a for a in articles if keep(tid, a.get(title_key, ""), a.get(summary_key, ""), a.get("source"))]
