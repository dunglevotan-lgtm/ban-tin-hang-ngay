# -*- coding: utf-8 -*-
"""Tải mô hình dịch VinAI en2vi-v2 từ Hugging Face rồi nén sang định dạng CTranslate2 (chạy 1 lần; bot GitHub dùng file này).
Kết quả: models/vinai-en2vi-v2 (chữ cái/tokenizer) và models/vinai-en2vi-ct2 (mô hình đã nén ~410 MB)."""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(BASE, "models", "vinai-en2vi-v2")
OUT = os.path.join(BASE, "models", "vinai-en2vi-ct2")

if os.path.exists(os.path.join(OUT, "model.bin")) and os.path.exists(os.path.join(SRC, "sentencepiece.bpe.model")):
    print("Mô hình đã có sẵn, bỏ qua.")
    sys.exit(0)

from huggingface_hub import snapshot_download

snapshot_download("vinai/vinai-translate-en2vi-v2", local_dir=SRC,
                  allow_patterns=["config.json", "generation_config.json", "pytorch_model.bin", "sentencepiece.bpe.model"])
conv = os.path.join(os.path.dirname(sys.executable), "ct2-transformers-converter")
subprocess.check_call([conv, "--model", SRC, "--output_dir", OUT, "--quantization", "int8", "--force"])
print("Xong:", OUT)
