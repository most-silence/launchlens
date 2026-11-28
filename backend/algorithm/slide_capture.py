# -*- coding: utf-8 -*-
"""发布会幻灯片抓取：检测画面变化，抓取播放过的每一页 PPT。

与"每章选 1 张关键帧"不同，这条支线只关心屏幕内容本身：
1. 按秒抽中分辨率帧，计算整帧 + 大屏 ROI 差异，检测翻页/切场景峰值；
2. 峰值去抖后，从原视频精确抽取该时刻的高清帧；
3. 每页做本地 OCR，用文字指纹去重（同一页重复出现只保留一次）；
4. 输出 slides.json、slides/*.jpg、slides.pdf。

主持人动作只影响局部，整帧差异阈值过滤后不会误判为翻页。
"""
import json
import logging
import re
import subprocess
from pathlib import Path

from backend.runtime import paths as runtime_paths

FEATURE_W, FEATURE_H = 96, 54
ROI_X1, ROI_Y1, ROI_X2, ROI_Y2 = 0.02, 0.08, 0.52, 0.64


def _ffmpeg_bin() -> str:
    return runtime_paths.ffmpeg_path()


def _feature(img, roi_only: bool = False):
    import cv2
    import numpy as np
    if img is None:
        return None
    if roi_only:
        h, w = img.shape[:2]
        img = img[int(h * ROI_Y1):int(h * ROI_Y2), int(w * ROI_X1):int(w * ROI_X2)]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (FEATURE_W, FEATURE_H)).astype(np.float32)


def probe_frames(video_path: str, work_dir: str, fps: float = 1.0, width: int = 640) -> list:
    """抽中分辨率帧用于变化检测和 OCR。返回 (帧路径, 秒) 列表。"""
    frame_dir = Path(work_dir) / "slide_probe"
    frame_dir.mkdir(parents=True, exist_ok=True)
    for old in frame_dir.glob("p_*.jpg"):
        old.unlink()
    cmd = [
        _ffmpeg_bin(), "-v", "error", "-i", video_path,
        "-vf", f"fps={fps},scale={width}:-2", "-q:v", "4",
        str(frame_dir / "p_%05d.jpg"),
    ]
    subprocess.run(cmd, check=True)
    paths = sorted(frame_dir.glob("p_*.jpg"))
    return [(str(p), (i + 1) / fps) for i, p in enumerate(paths)]


def detect_change_points(frames: list, full_threshold: float, roi_threshold: float,
                         min_gap: int = 3) -> list:
    """检测画面变化点。整帧或大屏 ROI 任一超阈值即候选；连拍取峰值。"""
    import cv2
    import numpy as np

    full_vals = []
    roi_vals = []
    prev_full = prev_roi = None
    for path, _ in frames:
        img = cv2.imread(path)
        f = _feature(img, roi_only=False)
        r = _feature(img, roi_only=True)
        full_vals.append(float(np.mean(np.abs(f - prev_full)) / 255.0) if prev_full is not None else 0.0)
        roi_vals.append(float(np.mean(np.abs(r - prev_roi)) / 255.0) if prev_roi is not None else 0.0)
        prev_full, prev_roi = f, r

    score = [max(a, b) for a, b in zip(full_vals, roi_vals)]
    triggered = [i for i, s in enumerate(score) if s >= full_threshold or roi_vals[i] >= roi_threshold]

    picks = []
    for i in triggered:
        lo, hi = i, i
        while lo > 0 and score[lo - 1] >= full_threshold * 0.7:
            lo -= 1
        while hi + 1 < len(score) and score[hi + 1] >= full_threshold * 0.7:
            hi += 1
        if i != max(range(lo, hi + 1), key=lambda k: score[k]):
            continue
        if picks and i - picks[-1] < min_gap:
            if score[i] > score[picks[-1]] * 1.35:
                picks[-1] = i
            continue
        picks.append(i)
    return [{"index": i, "second": frames[i][1], "score": round(score[i], 4)} for i in picks]


def _text_fingerprint(text: str) -> str:
    cleaned = re.sub(r"[\s\W_]+", "", str(text or ""))
    return cleaned[:160]


def _similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _ocr_lines(ocr, image_path: str) -> str:
    result, _ = ocr(image_path)
    return "\n".join(str(item[1]).strip() for item in (result or []) if len(item) > 1)


def _meaningful_text(text: str) -> bool:
    """是否有实质文字：中文/字母/数字至少 2 个字符，排除 ®/香/29 等 OCR 噪声。"""
    tokens = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", str(text or ""))
    return len(tokens) >= 2


def capture_slides(video_path: str, output_dir: str,
                   full_threshold: float = 0.09, roi_threshold: float = 0.055,
                   min_gap: int = 3, dedup_similarity: float = 0.72,
                   force_interval: int = 45, near_duplicate_gap: int = 20,
                   blank_gap: int = None) -> dict:
    """抓取全部幻灯片。返回统计信息。"""
    from rapidocr_onnxruntime import RapidOCR

    out = Path(output_dir)
    slides_dir = out / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)
    for old in slides_dir.glob("*.jpg"):
        old.unlink()

    work_dir = str(out)
    frames = probe_frames(video_path, work_dir, fps=1.0, width=640)
    if not frames:
        return {"slides": 0, "error": "no frames"}

    points = detect_change_points(frames, full_threshold, roi_threshold, min_gap)
    # 强制兜底采样：长时间无变化时也按固定间隔取一帧，避免漏掉静态展示页
    forced = set(range(0, len(frames), max(1, force_interval)))
    candidate_idx = sorted(set(p["index"] for p in points) | forced)

    logging.info("幻灯片候选帧 %d 个（变化点 %d + 兜底 %d）",
                 len(candidate_idx), len(points), len(forced))

    # 无实质文字的帧（演讲者人像/过渡画面）默认按较大间隔采样，避免原图报告
    # 被大量人像页淹没。0 表示完全跳过无文字帧。
    if blank_gap is None:
        try:
            import os
            blank_gap = int(os.getenv("VIDEO_DEVOUR_SLIDE_BLANK_GAP", "30"))
        except Exception:
            blank_gap = 30

    ocr = RapidOCR()
    slides = []
    seen_fingerprints = []
    seen_seconds = []
    blank_seconds = []
    for n, idx in enumerate(candidate_idx, 1):
        frame_path, second = frames[idx]
        text = _ocr_lines(ocr, frame_path)
        meaningful = _meaningful_text(text)
        fp = _text_fingerprint(text)
        # 无实质文字：跳过或按 blank_gap 稀疏采样（人像页不进原图报告）
        if not meaningful:
            if blank_gap <= 0 or any(abs(second - s) < blank_gap for s in blank_seconds):
                continue
            blank_seconds.append(second)
        # 有文字：按文字相似度去重
        duplicate = False
        if meaningful and fp and len(fp) >= 2:
            duplicate = any(
                _similarity(fp, old) >= dedup_similarity
                or (_similarity(fp, old) >= 0.55 and abs(second - t) <= near_duplicate_gap)
                for old, t in zip(seen_fingerprints, seen_seconds)
            )
        if duplicate:
            continue
        seen_fingerprints.append(fp if fp and len(fp) >= 2 else f"__frame_{second:.0f}")
        seen_seconds.append(second)

        slide_id = f"s_{n:03d}"
        dest = slides_dir / f"{slide_id}_{int(second):04d}s.jpg"
        from shutil import copyfile
        copyfile(frame_path, dest)
        slides.append({
            "slide_id": slide_id,
            "timestamp": round(second, 2),
            "timestamp_text": f"{int(second) // 3600:02d}:{int(second) % 3600 // 60:02d}:{int(second) % 60:02d}",
            "path": str(Path("slides") / dest.name),
            "ocr_text": text,
            "has_text": meaningful,
        })

    (out / "slides.json").write_text(
        json.dumps(slides, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with_text = sum(1 for s in slides if s["has_text"])
    logging.info("幻灯片抓取完成：%d 页（有实质文字 %d 页，过滤人像/空画面 %d 帧）",
                 len(slides), with_text, len(candidate_idx) - len(slides))
    return {"slides": len(slides), "with_text": with_text,
            "change_points": len(points), "candidates": len(candidate_idx),
            "blank_gap": blank_gap}


def export_pdf_with_footer(output_dir: str, filename: str, items: list,
                           time_key: str = "timestamp_text",
                           show_footer: bool = True) -> str:
    """通用图片 PDF：每页一张图。

    show_footer=True 时页脚含视频时间（居中）与页码（右下）；
    False 时为纯图片页（原图报告用，无任何标题/页码/描述文字）。
    """
    items = [x for x in items if (Path(output_dir) / x.get("path", "")).exists()]
    if not items:
        return ""
    try:
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.units import cm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.platypus import BaseDocTemplate, PageTemplate, Frame, Image, PageBreak
    except ImportError:
        logging.warning("reportlab 不可用，跳过 PDF 导出")
        return ""

    font = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    except Exception:
        font = "Helvetica"

    path = str(Path(output_dir) / filename)
    width, height = landscape(A4)
    total = len(items)
    times = {i + 1: str(x.get(time_key, "")) for i, x in enumerate(items)}

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(font, 7)
        canvas.setFillColorRGB(0.45, 0.45, 0.45)
        page = canvas.getPageNumber()
        canvas.drawCentredString(width / 2, 0.45 * cm, times.get(page, ""))
        canvas.drawRightString(width - 1.2 * cm, 0.45 * cm, f"{page} / {total}")
        canvas.restoreState()

    frame = Frame(1.2 * cm, 1.1 * cm, width - 2.4 * cm, height - 2.0 * cm, id="body")
    # reportlab 要求 onPage 可调用：无页脚时用空回调（不能传 None）
    no_footer = lambda canvas, doc_: None
    doc = BaseDocTemplate(path, pagesize=landscape(A4))
    doc.addPageTemplates([PageTemplate(
        id="main", frames=[frame],
        onPage=on_page if show_footer else no_footer)])

    from PIL import Image as PILImage
    story = []
    for i, item in enumerate(items):
        image_path = Path(output_dir) / item["path"]
        with PILImage.open(image_path) as im:
            iw, ih = im.size
        scale = min((width - 2.4 * cm) / iw, (height - 2.4 * cm) / ih)
        story.append(Image(str(image_path), width=iw * scale, height=ih * scale, hAlign="CENTER"))
        if i < len(items) - 1:
            story.append(PageBreak())
    doc.build(story)
    return path


def export_pdf_full_bleed(output_dir: str, filename: str, items: list) -> str:
    """无白边图片 PDF：每页尺寸等于图片尺寸，图片从 (0,0) 铺满整页。

    用于原图报告：不留 A4 页边距、不加任何文字，PDF 里只有图片本身。
    """
    items = [x for x in items if (Path(output_dir) / x.get("path", "")).exists()]
    if not items:
        return ""
    try:
        from reportlab.pdfgen import canvas as pdfcanvas
        from PIL import Image as PILImage
    except ImportError:
        logging.warning("reportlab/PIL 不可用，跳过 PDF 导出")
        return ""

    path = str(Path(output_dir) / filename)
    c = pdfcanvas.Canvas(path, pageCompression=1)
    for item in items:
        image_path = Path(output_dir) / item["path"]
        with PILImage.open(image_path) as im:
            iw, ih = im.size
        # 像素按 96 DPI 换算为 pt，避免页面物理尺寸过大（比例不变、无白边）
        pt_w, pt_h = iw * 72.0 / 96.0, ih * 72.0 / 96.0
        c.setPageSize((pt_w, pt_h))
        c.drawImage(str(image_path), 0, 0, width=pt_w, height=pt_h)
        c.showPage()
    c.save()
    return path


def export_slides_pdf(output_dir: str, slides: list) -> str:
    """生成原图报告 PDF：纯图片页（无标题/页码/描述），并剔除完全识别不到文字的页面。

    演讲者人像、过渡画面等无文字帧不进 PDF——它们对图文核对没有价值。
    判断以 OCR 结果为准：has_text 为真或 ocr_text 非空即保留。
    """
    # 以 OCR 文本为准：has_text 标志历史上有字符串/布尔混用，ocr_text 更可靠
    kept = [x for x in slides if str(x.get("ocr_text") or "").strip()]
    skipped = len(slides) - len(kept)
    if skipped:
        logging.info("原图报告 PDF：剔除 %d 页无文字画面，保留 %d 页", skipped, len(kept))
    return export_pdf_full_bleed(output_dir, "slides.pdf", kept)
