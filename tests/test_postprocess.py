# -*- coding: utf-8 -*-
"""P2 后处理单元测试：主题聚合与导出降级。"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm.postprocess import (
    build_theme_threads, export_highlights_ppt, export_keyframe_pdf,
    _extract_config_summary, build_slides_preview_html, build_highlights_preview_html,
    _preview_html,
)
from pptx import Presentation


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


def test_slide_evidence_and_config():
    with tempfile.TemporaryDirectory() as d:
        slides = [
            {"slide_id": "s_001", "timestamp": 5.0, "timestamp_text": "00:00:05",
             "path": "slides/s_001.jpg", "ocr_text": "阿维塔06TMax先锋版\n限时售价 19.99万元\n652公里 CLTC续航"},
            {"slide_id": "s_002", "timestamp": 60.0, "timestamp_text": "00:01:00",
             "path": "slides/s_002.jpg", "ocr_text": "零重力座椅 通风加热按摩\n香氛系统"},
        ]
        with open(os.path.join(d, "slides.json"), "w", encoding="utf-8") as fh:
            json.dump(slides, fh, ensure_ascii=False)
        cfg = _extract_config_summary(slides)
        assert cfg["model"] == "阿维塔06TMax先锋版", cfg
        assert "19.99" in cfg["prices"], cfg
        assert any("652" in s for s in cfg["specs"]), cfg
        themes = build_theme_threads(d, [])
        comfort = next((t for t in themes if t["name"] == "座舱舒适性"), None)
        assert comfort and any(e["type"] == "slide" for e in comfort["evidence"])
        print("PASS slide evidence and config")


def test_highlights_ppt_layout():
    with tempfile.TemporaryDirectory() as d:
        slides = [
            {"slide_id": "s_001", "timestamp": 5.0, "timestamp_text": "00:00:05",
             "path": "slides/s_001.jpg", "ocr_text": "阿维塔06TMax先锋版 19.99万元"},
            {"slide_id": "s_002", "timestamp": 60.0, "timestamp_text": "00:01:00",
             "path": "slides/s_002.jpg", "ocr_text": "零重力座椅 通风加热按摩"},
        ]
        with open(os.path.join(d, "slides.json"), "w", encoding="utf-8") as fh:
            json.dump(slides, fh, ensure_ascii=False)
        from PIL import Image as PILImage
        os.makedirs(os.path.join(d, "slides"), exist_ok=True)
        PILImage.new("RGB", (320, 180), "white").save(os.path.join(d, "slides", "s_002.jpg"))
        themes = [{
            "name": "座舱舒适性", "one_line_claim": "零重力座椅",
            "evidence_count": 2, "evidence": [
                {"type": "slide", "path": "slides/s_002.jpg", "timestamp_text": "00:01:00", "text": "零重力座椅"},
            ],
        }]
        # 主流程路径：rewrite=False，不调 LLM
        ppt = export_highlights_ppt(d, themes, [], rewrite=False)
        prs = Presentation(ppt)
        assert len(prs.slides) == 2, len(prs.slides)
        cover_text = " ".join(sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame)
        assert "阿维塔06TMax先锋版" in cover_text, cover_text
        assert "下探一层" in cover_text, cover_text
        print("PASS highlights PPT layout")

        # 异步增强路径：外部传入 rewrites，图注应使用专业转述
        ppt2 = export_highlights_ppt(d, themes, [], rewrite=False,
                                     rewrites=["零重力座椅支持通风加热按摩"])
        prs2 = Presentation(ppt2)
        captions = [sh.text_frame.text for s in list(prs2.slides)[1:] for sh in s.shapes
                    if sh.has_text_frame and '亮点' in sh.text_frame.text]
        assert any('零重力座椅支持通风加热按摩' in c for c in captions), captions
        print("PASS highlights external rewrites")


def test_pdf_footer():
    from backend.algorithm.slide_capture import export_pdf_with_footer
    with tempfile.TemporaryDirectory() as d:
        from PIL import Image as PILImage
        im = PILImage.new("RGB", (320, 180), "white")
        im.save(os.path.join(d, "s.jpg"))
        items = [{"path": "s.jpg", "timestamp_text": "00:00:05"}]
        pdf = export_pdf_with_footer(d, "t.pdf", items)
        # 用 pypdf 校验页脚只有时间与页码
        try:
            from pypdf import PdfReader
            text = PdfReader(pdf).pages[0].extract_text()
            assert "00:00:05" in text and "1 / 1" in text, text
            assert "OCR" not in text, text
        except ImportError:
            pass
        print("PASS pdf footer")


def test_slides_pdf_no_footer_and_no_blank_pages():
    """原图报告 PDF：纯图片无页脚，且剔除完全无文字的页面。"""
    from backend.algorithm.slide_capture import export_slides_pdf
    with tempfile.TemporaryDirectory() as d:
        from PIL import Image as PILImage
        os.makedirs(os.path.join(d, "slides"), exist_ok=True)
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            PILImage.new("RGB", (320, 180), "white").save(os.path.join(d, "slides", name))
        slides = [
            {"path": "slides/a.jpg", "timestamp_text": "00:00:01", "ocr_text": "价格 19.99 万", "has_text": True},
            {"path": "slides/b.jpg", "timestamp_text": "00:00:05", "ocr_text": "", "has_text": False},
            {"path": "slides/c.jpg", "timestamp_text": "00:00:09", "ocr_text": "续航 652 公里", "has_text": True},
        ]
        pdf = export_slides_pdf(d, slides)
        assert pdf and os.path.exists(pdf)
        # 页数应为 2（剔除无文字的 b 页）
        import re
        data = open(pdf, "rb").read()
        pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
        assert pages == 2, f"应为 2 页，实际 {pages}"
        # 无页码页脚
        assert b"1 / 2" not in data
        # 无白边：MediaBox 应贴合图片尺寸（320x180 px @96dpi = 240x135 pt），不是 A4
        mb = re.findall(rb"/MediaBox\s*\[([^\]]+)\]", data)
        assert mb and b"240 135" in mb[0], f"MediaBox 应贴合图片，实际 {mb[:1]}"
        print("PASS slides pdf no footer + no blank pages + full bleed")


def test_meaningful_text():
    from backend.algorithm.slide_capture import _meaningful_text
    assert _meaningful_text('') is False
    assert _meaningful_text('®') is False
    assert _meaningful_text('香') is False
    assert _meaningful_text('29') is True       # 两位数字视为有效（如价格）
    assert _meaningful_text('零重力座椅') is True
    assert _meaningful_text('HUAWEI') is True
    print("PASS meaningful text filter")


def test_slide_capture_reuse():
    from backend.algorithm.postprocess import run_slide_capture
    with tempfile.TemporaryDirectory() as d:
        slides = [{"slide_id": "s_001", "path": "slides/s_001.jpg",
                   "timestamp_text": "00:00:05", "ocr_text": "测试"}]
        with open(os.path.join(d, "slides.json"), "w", encoding="utf-8") as fh:
            json.dump(slides, fh, ensure_ascii=False)
        # 传入不存在的视频路径：若真的去抓取会失败；复用路径应直接成功
        stats = run_slide_capture("/nonexistent/video.mp4", d)
        assert stats.get("reused") is True, stats
        assert stats.get("slides") == 1, stats
        print("PASS slide capture reuse")


def test_preview_html():
    with tempfile.TemporaryDirectory() as d:
        slides = [
            {"slide_id": "s_001", "path": "slides/s_001.jpg",
             "timestamp_text": "00:00:05", "ocr_text": "阿维塔06T 19.99万元"},
        ]
        with open(os.path.join(d, "slides.json"), "w", encoding="utf-8") as fh:
            json.dump(slides, fh, ensure_ascii=False)
        html = build_slides_preview_html(d)
        assert "/static/" in html and "共 1 页" in html, html[:200]

        themes = [{
            "name": "安全性能", "one_line_claim": "顶级安全标准", "evidence_count": 1,
            "evidence": [{"type": "slide", "path": "slides/s_001.jpg",
                          "timestamp_text": "00:00:05", "text": "安全测试"}],
        }]
        with open(os.path.join(d, "theme_threads.json"), "w", encoding="utf-8") as fh:
            json.dump(themes, fh, ensure_ascii=False)
        h = build_highlights_preview_html(d)
        assert "安全性能" in h and "共 1 个亮点主题" in h, h[:200]
        print("PASS preview html")


def test_export_degrades_without_deps():
    with tempfile.TemporaryDirectory() as d:
        assert export_keyframe_pdf(d, []) == ""
        assert export_highlights_ppt(d, [], []) == ""
        print("PASS export degradation")


if __name__ == "__main__":
    test_theme_threads()
    test_slide_evidence_and_config()
    test_highlights_ppt_layout()
    test_pdf_footer()
    test_slides_pdf_no_footer_and_no_blank_pages()
    test_meaningful_text()
    test_slide_capture_reuse()
    test_preview_html()
    test_export_degrades_without_deps()
    print("ALL POSTPROCESS TESTS PASSED")
