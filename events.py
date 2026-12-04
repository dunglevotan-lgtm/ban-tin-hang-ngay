# -*- coding: utf-8 -*-
"""
Gộp các tin CÙNG MỘT SỰ KIỆN do nhiều báo đăng (kể cả khi nằm ở nhiều chủ đề khác nhau).
Không dùng AI: so sánh mức giống nhau của tiêu đề + tóm tắt bằng TF-IDF (từ hiếm như tên người, tên công ty có trọng số lớn).

Quy tắc:
  - Mỗi cụm tin cùng sự kiện chỉ giữ MỘT bản đại diện, đặt ở chủ đề có nhiều tin của cụm đó nhất.
  - Các báo còn lại được ghi vào mục "cũng đưa tin" của bản đại diện (và làm tăng điểm nổi bật của tin).
"""
import math
import re
import unicodedata
from collections import Counter, defaultdict

SIM = 0.42          # độ giống tối thiểu (0-1) giữa tin và bản đại diện của cụm
RARE_DF = 25        # từ xuất hiện ở <= số bài này được coi là "hiếm" (tên riêng, sự kiện cụ thể)
MIN_RARE_SHARED = 1  # hai tin cùng sự kiện phải chung ít nhất ngần này từ hiếm
MIN_SHARED = 3       # ... và chung ít nhất ngần này từ (tránh gộp nhầm các tiêu đề cùng khuôn mẫu)


def _toks(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return [w for w in re.findall(r"[a-z0-9]+", s) if len(w) > 1]


def merge_events(topics, debug=None):
    """topics: danh sách dict chủ đề (mỗi chủ đề có 'id' và 'articles'). Sửa tại chỗ, trả về số bài đã gộp.
    debug: nếu truyền vào một list thì ghi các cụm đã gộp vào đó (để kiểm tra)."""
    docs = [(t, a) for t in topics for a in t["articles"]]
    n = len(docs)
    if n < 2:
        return 0
    bags = []
    for _t, a in docs:
        bags.append(Counter(_toks(a["title_vi"]) * 3 + _toks((a.get("summary_vi") or "")[:160])))
    df = Counter()
    for b in bags:
        df.update(b.keys())
    vecs, rare = [], []
    for b in bags:
        v = {w: (1 + math.log(c)) * math.log(n / df[w]) for w, c in b.items() if df[w] < n * 0.08}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        vecs.append({w: x / norm for w, x in v.items()})
        rare.append({w for w in v if df[w] <= RARE_DF})
    inv = defaultdict(list)
    for k, v in enumerate(vecs):
        for w in v:
            inv[w].append(k)

    # xếp bài "đầy đủ nhất" lên trước để làm bản đại diện: nhiều báo đưa, có tóm tắt dài
    order = sorted(range(n), key=lambda k: (len(docs[k][1].get("also") or []), len(docs[k][1].get("summary_vi") or "")), reverse=True)
    cluster_of, reps = {}, []          # reps: danh sách chỉ số bài đại diện
    members = defaultdict(list)
    for k in order:
        best, best_sim = None, 0.0
        cand = set()
        for w in vecs[k]:
            if len(inv[w]) <= 80:
                cand.update(inv[w])
        for r in cand:
            if r not in cluster_of or cluster_of[r] != r:      # chỉ so với bản đại diện của cụm
                continue
            if len(rare[k] & rare[r]) < MIN_RARE_SHARED or len(vecs[k].keys() & vecs[r].keys()) < MIN_SHARED:
                continue
            sim = sum(x * vecs[r].get(w, 0.0) for w, x in vecs[k].items())
            if sim >= SIM and sim > best_sim:
                best, best_sim = r, sim
        if best is None:
            cluster_of[k] = k
            members[k] = [k]
        else:
            cluster_of[k] = best
            members[best].append(k)

    removed = 0
    drop = defaultdict(set)            # id chủ đề -> tập id() các bài bị bỏ
    for rep, ks in members.items():
        if len(ks) < 2:
            continue
        # chủ đề chính = chủ đề có nhiều tin của cụm nhất (hòa thì chọn chủ đề của bản đại diện)
        cnt = Counter(docs[k][0]["id"] for k in ks)
        top = max(cnt.values())
        main = docs[rep][0]["id"] if cnt[docs[rep][0]["id"]] == top else sorted(t for t, c in cnt.items() if c == top)[0]
        main_ks = [k for k in ks if docs[k][0]["id"] == main]
        keeper = max(main_ks, key=lambda k: (len(docs[k][1].get("summary_vi") or ""), len(docs[k][1].get("also") or [])))
        ka = docs[keeper][1]
        if debug is not None:
            debug.append([(docs[k][0]["id"], docs[k][1]["source"], docs[k][1]["title_vi"], k == keeper) for k in ks])
        have = {ka["source"]} | {x["source"] for x in ka.get("also", [])}
        for k in ks:
            if k == keeper:
                continue
            a = docs[k][1]
            for s, link in [(a["source"], a["link"])] + [(x["source"], x["link"]) for x in a.get("also", [])]:
                if s not in have:
                    ka.setdefault("also", []).append({"source": s, "link": link})
                    have.add(s)
            if not ka.get("image") and a.get("image"):
                ka["image"] = a["image"]
            drop[docs[k][0]["id"]].add(id(a))
            removed += 1
    for t in topics:
        if drop[t["id"]]:
            t["articles"] = [a for a in t["articles"] if id(a) not in drop[t["id"]]]
    return removed
