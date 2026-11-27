# -*- coding: utf-8 -*-
"""P2 后处理单元测试：主题聚合与导出降级。"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm.postprocess import build_theme_threads, export_highlights_ppt, export_keyframe_pdf


def test_theme_threads():
    with tempfile.TemporaryDirectory() as d:
        cards = [
            {
                "start_ms": 0,
                "card": {"summary": "零重力座椅与通风加热按摩全系标配", "key_points": ["座椅支持零重力模式"], "entities": []},
            },
            {
                "start_ms": 600000,
                "card": {"summary": "896线激光雷达支持智能泊车与主动刹车", "key_points": ["27个传感器"], "entities": []},
            },
        ]
        metas = [{
            "frame_id": "f_0001",
            "path": "keyframes/01_座舱.jpg",
            "chapter": "座舱",
            "timestamp": 120.0,
            "timestamp_text": "00:02:00",
            "ocr_text": "零重力座椅 香氛系统",
        }]
        with open(os.path.join(d, "window_cards.json"), "w", encoding="utf-8") as fh:
            json.dump(cards, fh, ensure_ascii=False)
        themes = build_theme_threads(d, metas)
        names = [t["name"] for t in themes]
        assert "座舱舒适性" in names, names
        assert "智能驾驶" in names, names
        comfort = next(t for t in themes if t["name"] == "座舱舒适性")
        assert comfort["evidence_count"] >= 2
        assert any(e["type"] == "keyframe" for e in comfort["evidence"])
        print("PASS build_theme_threads")


def test_export_degrades_without_deps():
    with tempfile.TemporaryDirectory() as d:
        assert export_keyframe_pdf(d, []) == ""
        assert export_highlights_ppt(d, [], []) == ""
        print("PASS export degradation")


if __name__ == "__main__":
    test_theme_threads()
    test_export_degrades_without_deps()
    print("ALL POSTPROCESS TESTS PASSED")
