# -*- coding: utf-8 -*-
"""
"Google Dịch riêng" chạy ngay trên máy: dịch Anh -> Việt bằng mô hình VinAI (đã nén bằng CTranslate2).
Không cần mạng, không bị chặn, dịch cả câu theo ngữ cảnh (không dịch từng từ).
Mô hình nằm ở thư mục models\\vinai-en2vi-ct2 (file model.bin) và models\\vinai-en2vi-v2 (sentencepiece.bpe.model).
"""
import os
import re
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
CT2_DIR = os.path.join(BASE, "models", "vinai-en2vi-ct2")
SPM_FILE = os.path.join(BASE, "models", "vinai-en2vi-v2", "sentencepiece.bpe.model")

_lock = threading.Lock()
_state = {"tr": None, "sp": None, "tried": False}


def available():
    return os.path.exists(os.path.join(CT2_DIR, "model.bin")) and os.path.exists(SPM_FILE)


def _load():
    with _lock:
        if _state["tried"]:
            return _state["tr"] is not None
        _state["tried"] = True
        try:
            nv = os.path.join(BASE, ".venv", "Lib", "site-packages", "nvidia", "cublas", "bin")
            if os.path.isdir(nv):                       # thư viện cho card đồ họa NVIDIA (nếu có)
                os.environ["PATH"] = nv + os.pathsep + os.environ.get("PATH", "")
            import ctranslate2
            import sentencepiece as spm
            tr = None
            try:
                if ctranslate2.get_cuda_device_count() > 0:       # ưu tiên card đồ họa: nhanh gấp ~3 lần
                    tr = ctranslate2.Translator(CT2_DIR, device="cuda", compute_type="int8_float16")
                    _state["device"] = "GPU"
            except Exception:
                tr = None
            if tr is None:
                threads = max(1, (os.cpu_count() or 4) // 2)
                tr = ctranslate2.Translator(CT2_DIR, device="cpu", compute_type="int8",
                                            inter_threads=2, intra_threads=threads)
                _state["device"] = "CPU"
            _state["tr"] = tr
            _state["sp"] = spm.SentencePieceProcessor(model_file=SPM_FILE)
            print(f"   (bộ dịch nội bộ VinAI đã sẵn sàng, chạy bằng {_state['device']})", flush=True)
            return True
        except Exception as ex:
            print("   (không nạp được bộ dịch nội bộ:", type(ex).__name__, str(ex)[:120], ")", flush=True)
            return False


GLOSSARY_FILE = os.path.join(BASE, "glossary.json")


def _glossary():
    """Bảng sửa từ do bạn tự chỉnh trong glossary.json: {"cụm sai": "cụm đúng", ...} (áp dụng sau khi dịch)."""
    try:
        import json
        with open(GLOSSARY_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("replace", {})
    except Exception:
        return {}


def _prep(text):
    """Tiêu đề báo hay viết Hoa Từng Chữ Đầu -> đưa về dạng câu thường và thêm dấu chấm để mô hình hiểu là một câu.
    Trả về (câu đưa vào dịch, tập tên riêng đã bị hạ chữ, có thêm dấu chấm không)."""
    words = text.split()
    big = [w for w in words if len(w) > 3]
    restored = {}
    if len(words) >= 4 and big and sum(w[0].isupper() for w in big) / len(big) >= 0.6:
        new = [words[0]]
        for w in words[1:]:
            core = w.strip(".,:;!?\"'“”‘’()")
            if core.isupper() or any(c.isupper() for c in core[1:]) or re.search(r"\d", core):
                new.append(w)                      # viết tắt/tên hãng viết liền (NVIDIA, OpenAI, C3.ai) giữ nguyên
            else:
                new.append(w.lower())
                if len(core) > 2 and core[0].isupper():
                    restored[core.lower()] = core  # nhớ lại để trả chữ Hoa cho tên riêng nếu bản dịch giữ nguyên tên
        text = " ".join(new)
    added = False
    if not re.search(r"[.!?…:”\"')]$", text):
        text += "."
        added = True
    return text, restored, added


def _post(out, restored, added, gloss):
    out = out.strip()
    if added and out.endswith("."):
        out = out[:-1].rstrip()
    out = out.replace("?.", "?").replace("!.", "!")
    for low, orig in restored.items():
        out = re.sub(r"(?<!\w)" + re.escape(low) + r"(?!\w)", orig, out)
    for bad, good in gloss.items():
        out = out.replace(bad, good)
    if out:
        out = out[0].upper() + out[1:]
    return out


def translate_lines(lines, beam=4):
    """Dịch danh sách câu Anh -> Việt. Trả về danh sách cùng độ dài (None nếu câu nào lỗi)."""
    if not lines or not _load():
        return [None] * len(lines)
    tr, sp = _state["tr"], _state["sp"]
    gloss = _glossary()
    clean = [re.sub(r"\s+", " ", l or "").strip() for l in lines]
    prepped = [_prep(l) if l else ("", {}, False) for l in clean]
    src = []
    for l, _, _ in prepped:
        toks = sp.encode(l, out_type=str)[:200] if l else []
        src.append(toks + ["</s>", "en_XX"])
    order = sorted(range(len(src)), key=lambda i: len(src[i]))      # câu cùng độ dài dịch chung lô -> nhanh hơn
    out = [None] * len(lines)
    try:
        results = tr.translate_batch([src[i] for i in order], target_prefix=[["vi_VN"]] * len(order),
                                     beam_size=beam, max_batch_size=48, batch_type="examples",
                                     max_decoding_length=256, repetition_penalty=1.05,
                                     no_repeat_ngram_size=4)
        for idx, res in zip(order, results):
            toks = [t for t in res.hypotheses[0] if t not in ("vi_VN", "</s>", "<s>")]
            text = sp.decode(toks).strip()
            _, restored, added = prepped[idx]
            out[idx] = _post(text, restored, added, gloss) or None
    except Exception as ex:
        print("   (bộ dịch nội bộ lỗi:", type(ex).__name__, str(ex)[:120], ")", flush=True)
    return out
