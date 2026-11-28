# -*- coding: utf-8 -*-
"""大纲 LLM 失败时的窗口卡片兜底测试。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm import settings_store
settings_store.apply_to_config()
from backend.algorithm.pipeline import _fallback_outline_from_cards


def test_fallback_outline():
    cards = [
        {"window_index": 0, "start_ms": 9000, "end_ms": 600000,
         "card": {"summary": "第一章内容概要"}},
        {"window_index": 1, "start_ms": 600000, "end_ms": 1200000,
         "card": {"summary": "第二章内容概要"}},
    ]
    outline = _fallback_outline_from_cards(cards)
    assert outline.startswith("# "), outline
    assert outline.count("## ") == 2, outline
    assert "第一章内容概要" in outline and "第二章内容概要" in outline, outline
    assert "00:09" in outline and "10:00" in outline, outline
    print("PASS fallback outline")


if __name__ == "__main__":
    test_fallback_outline()
    print("ALL OUTLINE FALLBACK TESTS PASSED")
