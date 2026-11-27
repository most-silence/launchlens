# -*- coding: utf-8 -*-
"""P2 后处理：关键帧 OCR、主题线索聚合、关键帧 PDF 与亮点 PPT。

所有产物直接写入任务输出目录，不修改 ASR / 大纲 / 报告主链路。
"""
import base64
import glob
import hashlib
import json
import logging
import os
import re
from pathlib import Path

from backend.algorithm import timing
from backend.algorithm import settings_store

OCR_SYSTEM = "你是 OCR 助手。只输出 JSON，不要解释，不要代码块。"
OCR_PROMPT = (
    "提取图片中所有可见文字，按画面从上到下、从左到右排列。"
    "保留数字、型号、英文缩写和单位，不要描述图片，不要推测。"
    '只输出 JSON：{"text":"识别到的文字，行间用换行分隔"}'
)

TAXONOMY = {
    "座舱舒适性": ["座椅", "零重力", "通风", "加热", "按摩", "空调", "香氛", "净化", "后排", "乘坐", "沙发"],
    "智能驾驶": ["智驾", "辅助驾驶", "激光雷达", "传感器", "泊车", "刹车", "算力", "芯片", "ADAS", "端到端", "识别"],
    "三电与补能": ["电池", "续航", "充电", "超充", "千瓦", "kW", "CLTC", "宁德时代", "电驱", "能耗", "度电"],
    "安全性能": ["安全", "碰撞", "气囊", "车身", "测试", "防护", "失控", "涉水"],
    "外观与内饰": ["设计", "配色", "外观", "内饰", "屏幕", "音响", "灯", "车漆", "轮毂"],
    "价格与权益": ["售价", "价格", "权益", "优惠", "零息", "万元", "抵扣", "限时", "订金"],
}


def _md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _fmt_ts(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def _find_frame_origin(keyframe_path: str, output_dir: str) -> dict:
    """通过文件哈希找到关键帧对应的候选帧，反推精确时间戳。"""
    chapters_path = Path(output_dir) / "chapters.json"
    chapters = []
    if chapters_path.exists():
        try:
            chapters = json.loads(chapters_path.read_text(encoding="utf-8")).get("chapters", [])
        except Exception:
            chapters = []
    target = _md5(keyframe_path)
    frames_per_chapter = int(os.getenv("VIDEO_DEVOUR_FRAMES_PER_CHAPTER", "10") or 10)
    for chapter in chapters:
        frame_dir = Path(output_dir) / chapter.get("frame_dir", "")
        if not frame_dir.is_dir():
            continue
        for frame in sorted(frame_dir.glob("*.jpg")):
            if _md5(str(frame)) != target:
                continue
            match = re.search(r"(\d+)$", frame.stem)
            index = int(match.group(1)) if match else 1
            start = float(chapter.get("start") or 0.0)
            end = float(chapter.get("end") or start)
            step = (end - start) / max(1, frames_per_chapter)
            timestamp = start + step * (index - 0.5)
            return {
                "chapter": chapter.get("heading", ""),
                "timestamp": round(timestamp, 2),
                "timestamp_text": _fmt_ts(timestamp),
                "source_frame": str(frame.relative_to(output_dir)),
                "time_approx": False,
            }
    name = Path(keyframe_path).stem
    chapter_name = name.split("_", 1)[1] if "_" in name else name
    for chapter in chapters:
        if chapter.get("heading") == chapter_name:
            timestamp = (float(chapter.get("start") or 0) + float(chapter.get("end") or 0)) / 2
            return {
                "chapter": chapter_name,
                "timestamp": round(timestamp, 2),
                "timestamp_text": _fmt_ts(timestamp),
                "source_frame": "",
                "time_approx": True,
            }
    return {"chapter": chapter_name, "timestamp": 0.0, "timestamp_text": "00:00:00", "source_frame": "", "time_approx": True}


def _parse_json_response(text: str) -> str:
    if not text:
        return ""
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return ""
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return ""
    return str(data.get("text") or "").strip()


def extract_keyframe_ocr(output_dir: str) -> list:
    """抽取关键帧文字：优先本地 RapidOCR，失败再尝试视觉语言模型。"""
    keyframe_dir = Path(output_dir) / "keyframes"
    if not keyframe_dir.is_dir():
        return []

    local_ocr = None
    try:
        from rapidocr_onnxruntime import RapidOCR
        local_ocr = RapidOCR()
        logging.info("本地 RapidOCR 初始化成功")
    except Exception as e:
        logging.warning("本地 RapidOCR 不可用，回退 VLM OCR: %s", e)

    client = None
    vlm_model = ""
    if local_ocr is None:
        settings = settings_store.load_settings()
        api_key = settings.get("vlm_api_key") or ""
        base_url = (settings.get("vlm_api_url") or "").strip()
        vlm_model = settings.get("vlm_model_type") or ""
        if api_key and base_url and vlm_model:
            try:
                from openai import OpenAI
                client = OpenAI(api_key=api_key, base_url=base_url, timeout=90.0)
            except Exception as e:
                logging.warning("OCR 客户端初始化失败: %s", e)

    metas = []
    with timing.track("步骤13_关键帧OCR", category="vlm"):
        for index, path in enumerate(sorted(keyframe_dir.glob("*.jpg")), 1):
            meta = _find_frame_origin(str(path), output_dir)
            meta.update({
                "frame_id": f"f_{index:04d}",
                "filename": path.name,
                "path": str(Path("keyframes") / path.name),
                "ocr_text": "",
                "ocr_status": "skipped",
            })
            if local_ocr is not None:
                try:
                    result, _ = local_ocr(str(path))
                    lines = [str(item[1]).strip() for item in (result or []) if len(item) > 1]
                    meta["ocr_text"] = "\n".join(lines)
                    meta["ocr_status"] = "rapidocr" if lines else "empty"
                except Exception as e:
                    meta["ocr_status"] = "failed"
                    logging.warning("关键帧 %s 本地 OCR 失败: %s", path.name, e)
            elif client:
                try:
                    with open(path, "rb") as fh:
                        data_url = "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode()
                    response = client.chat.completions.create(
                        model=vlm_model,
                        messages=[{
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": data_url}},
                                {"type": "text", "text": OCR_PROMPT},
                            ],
                        }],
                        max_tokens=600,
                    )
                    text = _parse_json_response(response.choices[0].message.content or "")
                    meta["ocr_text"] = text
                    meta["ocr_status"] = "vlm" if text else "empty"
                except Exception as e:
                    meta["ocr_status"] = "failed"
                    logging.warning("关键帧 %s VLM OCR 失败: %s", path.name, e)
            metas.append(meta)
    Path(output_dir, "keyframes_meta.json").write_text(
        json.dumps(metas, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return metas


def _theme_scores(text: str) -> dict:
    scores = {}
    for theme, keywords in TAXONOMY.items():
        score = sum(text.count(keyword) for keyword in keywords)
        if score:
            scores[theme] = score
    return scores


def build_theme_threads(output_dir: str, keyframe_metas: list = None) -> list:
    """基于窗口卡片与关键帧元数据生成跨章节亮点线索。"""
    keyframe_metas = keyframe_metas if keyframe_metas is not None else []
    cards_path = Path(output_dir) / "window_cards.json"
    cards = []
    if cards_path.exists():
        try:
            cards = json.loads(cards_path.read_text(encoding="utf-8"))
        except Exception:
            cards = []

    threads = {}

    def add_evidence(theme, evidence):
        thread = threads.setdefault(theme, {"theme": theme, "evidence": [], "score": 0})
        thread["evidence"].append(evidence)
        thread["score"] += 1

    for card in cards:
        payload = card.get("card") or {}
        text = " ".join([
            str(payload.get("summary") or ""),
            " ".join(str(x) for x in (payload.get("key_points") or [])),
            " ".join(str(x.get("name") or "") for x in (payload.get("entities") or []) if isinstance(x, dict)),
        ])
        for theme, score in _theme_scores(text).items():
            add_evidence(theme, {
                "type": "asr_window",
                "timestamp_text": _fmt_ts(card.get("start_ms", 0) / 1000),
                "timestamp_ms": card.get("start_ms", 0),
                "text": str(payload.get("summary") or "")[:240],
                "confidence": 0.8 if score > 1 else 0.6,
            })

    for meta in keyframe_metas:
        text = f"{meta.get('chapter', '')} {meta.get('ocr_text', '')}"
        for theme, score in _theme_scores(text).items():
            add_evidence(theme, {
                "type": "keyframe",
                "timestamp_text": meta.get("timestamp_text", ""),
                "timestamp_ms": int(float(meta.get("timestamp") or 0) * 1000),
                "frame_id": meta.get("frame_id", ""),
                "filename": meta.get("filename", ""),
                "text": str(meta.get("ocr_text") or "")[:240],
                "confidence": 0.9 if score > 1 else 0.7,
            })

    result = []
    for theme, thread in sorted(threads.items(), key=lambda item: -item[1]["score"]):
        evidence = sorted(thread["evidence"], key=lambda e: e.get("timestamp_ms", 0))
        claim_source = next((e["text"] for e in evidence if e.get("text")), theme)
        result.append({
            "theme_id": re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "_", theme),
            "name": theme,
            "one_line_claim": claim_source[:120],
            "importance_score": round(min(1.0, 0.3 + thread["score"] * 0.1), 2),
            "evidence_count": thread["score"],
            "evidence": evidence,
        })
    Path(output_dir, "theme_threads.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def export_keyframe_pdf(output_dir: str, keyframe_metas: list) -> str:
    """生成带时间戳、章节、OCR 与主题标签的关键帧 PDF。"""
    if not keyframe_metas:
        return ""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import cm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.platypus import SimpleDocTemplate, Image, Paragraph, Spacer
    except ImportError:
        logging.warning("reportlab 不可用，跳过关键帧 PDF")
        return ""

    font = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    except Exception:
        pass
    path = str(Path(output_dir) / "keyframes.pdf")
    width, height = landscape(A4)
    doc = SimpleDocTemplate(
        path, pagesize=landscape(A4),
        leftMargin=1.6 * cm, rightMargin=1.6 * cm,
        topMargin=1.2 * cm, bottomMargin=1.2 * cm,
    )
    style = ParagraphStyle("cn", fontName=font, fontSize=10, leading=14, textColor=colors.black)
    title_style = ParagraphStyle("title", fontName=font, fontSize=16, leading=20, spaceAfter=8)
    story = []
    for meta in keyframe_metas:
        image_path = Path(output_dir) / meta["path"]
        if not image_path.exists():
            continue
        from PIL import Image as PILImage
        with PILImage.open(image_path) as im:
            iw, ih = im.size
        max_w = width - 3.2 * cm
        max_h = height - 5.2 * cm
        scale = min(max_w / iw, max_h / ih)
        story.append(Paragraph(f"关键帧 {meta['frame_id']} · {meta.get('chapter', '')}", title_style))
        story.append(Image(str(image_path), width=iw * scale, height=ih * scale))
        story.append(Spacer(1, 8))
        ocr = (meta.get("ocr_text") or "").replace("\n", " / ") or "（未识别到文字）"
        line = (
            f"时间戳：{meta.get('timestamp_text', '')} ｜ 来源：{meta.get('source_frame') or '章节中点'} ｜ "
            f"OCR：{ocr[:240]}"
        )
        story.append(Paragraph(line, style))
    doc.build(story)
    return path


def export_highlights_ppt(output_dir: str, themes: list, keyframe_metas: list) -> str:
    """生成亮点 PPT，按证据量自适应密度。"""
    if not themes:
        return ""
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except ImportError:
        logging.warning("python-pptx 不可用，跳过亮点 PPT")
        return ""

    path = str(Path(output_dir) / "highlights.pptx")
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    image_map = {m.get("frame_id"): m for m in keyframe_metas}

    def add_text(slide, left, top, width, height, text, size=16, bold=False):
        box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
        tf = box.text_frame
        tf.word_wrap = True
        for i, line in enumerate(str(text or "").split("\n")[:12]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            run = p.add_run()
            run.text = line[:160]
            run.font.size = Pt(size)
            run.font.bold = bold
            run.font.name = "Microsoft YaHei"

    for theme in themes[:12]:
        evidence = theme.get("evidence", [])
        frames = [e for e in evidence if e.get("frame_id") and e.get("frame_id") in image_map]
        image_count = min(4, len(frames))
        density = "loose" if len(evidence) <= 2 and image_count <= 1 else (
            "medium" if len(evidence) <= 5 and image_count <= 2 else "compact"
        )
        slide = prs.slides.add_slide(blank)
        add_text(slide, 0.5, 0.35, 12.3, 0.7, theme.get("name", ""), size=26, bold=True)
        add_text(slide, 0.5, 1.05, 12.3, 0.9, theme.get("one_line_claim", ""), size=15)

        for i in range(image_count):
            meta = image_map[frames[i]["frame_id"]]
            image_path = Path(output_dir) / meta["path"]
            if not image_path.exists():
                continue
            if density == "loose":
                left, top, w = 0.6, 2.0, 7.4
            elif density == "medium":
                left, top, w = 0.6 + (i % 2) * 6.2, 2.0 + (i // 2) * 2.4, 5.7
            else:
                left, top, w = 0.6 + (i % 2) * 6.2, 2.0 + (i // 2) * 2.15, 5.7
            try:
                slide.shapes.add_picture(str(image_path), Inches(left), Inches(top), width=Inches(w))
            except Exception:
                continue

        bullets = [e.get("text", "") for e in evidence if e.get("text")][: (4 if density == "compact" else 6)]
        bullet_text = "\n".join(f"• {b}" for b in bullets)
        text_left = 8.3 if density == "loose" else 0.6
        text_top = 2.0 if density != "loose" else 2.1
        text_width = 4.4 if density == "loose" else 12.2
        text_height = 4.6 if density == "loose" else 1.2
        add_text(slide, text_left, text_top, text_width, text_height, bullet_text, size=13 if density == "compact" else 15)

    prs.save(path)
    return path


def run_postprocess(output_dir: str) -> dict:
    """执行全部 P2 后处理，返回产物路径。"""
    with timing.track("步骤13-15_P2后处理", category="postprocess"):
        metas = extract_keyframe_ocr(output_dir)
        themes = build_theme_threads(output_dir, metas)
        pdf_path = export_keyframe_pdf(output_dir, metas)
        ppt_path = export_highlights_ppt(output_dir, themes, metas)
    result = {
        "keyframes_meta": str(Path(output_dir) / "keyframes_meta.json"),
        "theme_threads": str(Path(output_dir) / "theme_threads.json"),
        "keyframes_pdf": pdf_path,
        "highlights_pptx": ppt_path,
    }
    logging.info("P2 后处理完成: %s", result)
    return result
