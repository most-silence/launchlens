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
    """基于窗口卡片、关键帧与全部幻灯片生成跨章节亮点线索。"""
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

    # 全部幻灯片：按 OCR 文字归入主题，作为亮点截图来源
    slides_path = Path(output_dir) / "slides.json"
    slides = []
    if slides_path.exists():
        try:
            slides = json.loads(slides_path.read_text(encoding="utf-8"))
        except Exception:
            slides = []
    for slide in slides:
        text = str(slide.get("ocr_text") or "")
        for theme, score in _theme_scores(text).items():
            add_evidence(theme, {
                "type": "slide",
                "timestamp_text": slide.get("timestamp_text", ""),
                "timestamp_ms": int(float(slide.get("timestamp") or 0) * 1000),
                "slide_id": slide.get("slide_id", ""),
                "path": slide.get("path", ""),
                "text": text[:240],
                "confidence": 0.95 if score > 1 else 0.75,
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
    """关键帧 PDF：每帧一页，页脚为视频时间与页码，无左下角文字。"""
    from backend.algorithm.slide_capture import export_pdf_with_footer
    return export_pdf_with_footer(output_dir, "keyframes.pdf", keyframe_metas)


def _extract_config_summary(slides: list) -> dict:
    """从幻灯片 OCR 中抽取车型、价格、核心参数，作为首页配置摘要。"""
    summary = {"model": "", "prices": [], "specs": []}
    price_re = re.compile(r"(\d{2,3}\.\d{1,2})\s*万元")
    spec_keywords = ("续航", "CLTC", "公里", "km", "kW", "千瓦", "加速", "秒",
                     "座椅", "激光雷达", "芯片", "算力", "零重力", "空调", "香氛")
    model_re = re.compile(r"(阿维塔|AVATR)\s*(\d{2}[A-Za-z]*)")
    for slide in slides:
        text = str(slide.get("ocr_text") or "")
        if not summary["model"]:
            m = model_re.search(text)
            if m:
                model = f"{m.group(1)}{m.group(2)}"
                # 尝试补上版本后缀（Max/先锋版等）
                suffix = re.search(rf"{re.escape(model)}(Max|Pro|Plus|先锋版|旗舰版)", text, re.I)
                if suffix:
                    model += suffix.group(1)
                summary["model"] = model
        for price in price_re.findall(text):
            if price not in summary["prices"]:
                summary["prices"].append(price)
        for line in text.split("\n"):
            line = line.strip()
            if 3 <= len(line) <= 30 and any(k in line for k in spec_keywords):
                if line not in summary["specs"]:
                    summary["specs"].append(line)
            if len(summary["specs"]) >= 8:
                break
        if summary["model"] and summary["prices"] and len(summary["specs"]) >= 5:
            break
    return summary


def _load_asr_index(output_dir: str) -> list:
    """读取 ASR 句级时间戳，返回 [(秒, 文本)] 供截图按时间匹配。"""
    idx = []
    for path in Path(output_dir).glob("*_asr_result.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data:
                for sent in item.get("transcript", []):
                    st = sent.get("start_time")
                    text = str(sent.get("sentence") or "").strip()
                    if st is not None and text:
                        idx.append((float(st), text))
        except Exception:
            continue
    return sorted(idx)


def _asr_near(index: list, timestamp_ms: int, max_lines: int = 2, window: float = 40.0) -> str:
    """取截图时间点附近（前后 window 秒）的 ASR 原话。"""
    t = timestamp_ms / 1000.0
    near = [(abs(ts - t), ts, txt) for ts, txt in index if abs(ts - t) <= window]
    near.sort()
    chosen = sorted((ts, txt) for _, ts, txt in near[:max_lines])
    return " ".join(txt for _, txt in chosen)


def rewrite_highlights(items: list) -> list:
    """把每张截图的（OCR 画面文字 + ASR 口播原话）改写成专业亮点转述。

    items: [{"id": str, "theme": str, "ocr": str, "asr": str}]
    返回同序的亮点文案列表。分批调用（每批 20 条），单批失败只降级该批，
    避免长视频 195 条一次性提交导致 prompt 过大、接口超时后全军覆没。
    """
    if not items:
        return []
    out = [""] * len(items)
    # 接口异常时可直接跳过 LLM 转述，用画面文字兜底，避免后处理整体卡死
    if os.getenv("VIDEO_DEVOUR_REWRITE_SKIP", "").lower() in ("1", "true", "yes"):
        logging.info("已禁用亮点专业转述，全部使用画面文字兜底")
        return out
    batch_size = max(5, int(os.getenv("VIDEO_DEVOUR_REWRITE_BATCH", "20")))
    try:
        from backend.algorithm.llm_handler import LLMHandler
        llm = LLMHandler()
    except Exception as e:
        logging.warning("亮点转述初始化失败，全部降级: %s", e)
        return out

    system = "你是专业的汽车产品文案撰写助手。"
    instruction = (
        "你是汽车发布会的产品专家。下面每张截图给出了「画面文字」和「口播原话」，"
        "请把它们改写成专业、书面、信息完整的亮点转述，供发布会亮点报告使用。\n"
        "要求：\n"
        "- 用第三人称客观表述，不出现「我们」「大家」「这个」「那个」等口语词；\n"
        "- 保留所有具体参数、型号、单位、功能名，不遗漏数字；\n"
        "- 每条一句话，40-80 字，语句通顺、像产品资料而非逐字转录；\n"
        "- 严格按输入编号逐条输出，一条一行，格式为「编号. 转述文本」，不要多余解释。\n\n"
    )
    for batch_start in range(0, len(items), batch_size):
        batch = items[batch_start:batch_start + batch_size]
        lines = []
        for j, it in enumerate(batch, 1):
            lines.append(
                f"{j}. 主题：{it.get('theme', '')}\n"
                f"   画面文字：{_shorten(it.get('ocr', ''), 100)}\n"
                f"   口播原话：{_shorten(it.get('asr', ''), 130)}"
            )
        prompt = instruction + "\n".join(lines)
        try:
            raw = llm.get_response(prompt, system_message=system)
            result = {}
            for line in (raw or "").splitlines():
                m = re.match(r"\s*(\d+)\s*[.、．:：]\s*(.+)", line)
                if m:
                    idx = int(m.group(1))
                    if 1 <= idx <= len(batch):
                        result[idx] = m.group(2).strip()
            for j in range(1, len(batch) + 1):
                out[batch_start + j - 1] = result.get(j, "")
        except Exception as e:
            logging.warning("亮点转述第 %d-%d 批失败，该批降级: %s",
                            batch_start + 1, batch_start + len(batch), e)

    done = sum(1 for x in out if x)
    logging.info("亮点专业转述完成：%d/%d 条（%d 批）",
                 done, len(items), (len(items) + batch_size - 1) // batch_size)
    return out


def _shorten(text: str, limit: int = 60) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def export_highlights_ppt(output_dir: str, themes: list, keyframe_metas: list,
                          rewrite: bool = True, rewrites: list = None) -> str:
    """亮点 PPT：首页配置+亮点下探，后续每主题一页，每张截图配图文声解释。"""
    if not themes:
        return ""
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
        from pptx.dml.color import RGBColor
    except ImportError:
        logging.warning("python-pptx 不可用，跳过亮点 PPT")
        return ""

    # 预览面板可能占用同名文件，先写临时名再原子替换
    tmp_path = str(Path(output_dir) / "highlights.pptx.tmp")
    final_path = str(Path(output_dir) / "highlights.pptx")
    path = tmp_path
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    def add_text(slide, left, top, width, height, text, size=16, bold=False, color=None):
        box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
        tf = box.text_frame
        tf.word_wrap = True
        for i, line in enumerate(str(text or "").split("\n")[:16]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            run = p.add_run()
            run.text = line[:180]
            run.font.size = Pt(size)
            run.font.bold = bold
            run.font.name = "Microsoft YaHei"
            if color:
                run.font.color.rgb = RGBColor(*color)

    def add_band(slide, top, height, color):
        shape = slide.shapes.add_shape(1, Inches(0), Inches(top), Inches(13.333), Inches(height))
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor(*color)
        shape.line.fill.background()

    slides_path = Path(output_dir) / "slides.json"
    slides = []
    if slides_path.exists():
        try:
            slides = json.loads(slides_path.read_text(encoding="utf-8"))
        except Exception:
            slides = []
    config = _extract_config_summary(slides)
    asr_index = _load_asr_index(output_dir)

    # ===== 第 1 页：配置信息 + 亮点下探 =====
    cover = prs.slides.add_slide(blank)
    add_band(cover, 0, 1.25, (24, 52, 92))
    add_text(cover, 0.6, 0.22, 12, 0.85, "发布会亮点总结",
             size=29, bold=True, color=(255, 255, 255))
    model = config["model"] or "阿维塔 06T Max"
    add_text(cover, 0.6, 1.4, 12, 0.55, f"车型：{model}", size=20, bold=True)
    y = 2.0
    if config["prices"]:
        add_text(cover, 0.6, y, 12, 0.5,
                 "限时售价：" + " / ".join(f"{x} 万元" for x in config["prices"][:4]),
                 size=16, color=(200, 40, 40))
        y += 0.6
    if config["specs"]:
        add_text(cover, 0.6, y, 12, 0.4, "核心参数", size=14, bold=True)
        add_text(cover, 0.6, y + 0.38, 12.2, 1.0,
                 "\n".join("• " + x for x in config["specs"][:5]), size=10)
        y += 1.6
    add_text(cover, 0.6, y, 12, 0.4, "亮点主题（下探一层）", size=14, bold=True)
    theme_lines = []
    for i, t in enumerate(themes[:8]):
        claim = _shorten(t.get("one_line_claim", ""), 34)
        theme_lines.append(
            f"{i + 1}. 【{t.get('name', '')}】{claim}（{t.get('evidence_count', 0)} 条证据）"
        )
    add_text(cover, 0.6, y + 0.38, 12.2, 2.4, "\n".join(theme_lines), size=11)

    # ===== 收集全部主题的截图，批量做专业亮点转述 =====
    theme_shots = []  # [(theme, shots, asr_all)]
    for theme in themes[:12]:
        evidence = theme.get("evidence", [])
        shots = []
        asr_all = " ".join(
            str(e.get("text") or "") for e in evidence if e.get("type") == "asr_window"
        )
        for e in evidence:
            p = e.get("path", "")
            ts = e.get("timestamp_text", "")
            tms = int(e.get("timestamp_ms") or 0)
            if e.get("type") == "slide" and p:
                shots.append({
                    "path": p, "ts": ts, "tms": tms,
                    "ocr": str(e.get("text") or ""),
                    "asr": _asr_near(asr_index, tms),
                })
            elif e.get("frame_id"):
                meta = next((m for m in keyframe_metas if m.get("frame_id") == e["frame_id"]), None)
                if meta:
                    tms = int(float(meta.get("timestamp") or 0) * 1000)
                    shots.append({
                        "path": meta.get("path", ""), "ts": meta.get("timestamp_text", ""),
                        "tms": tms,
                        "ocr": str(meta.get("ocr_text") or ""),
                        "asr": _asr_near(asr_index, tms),
                    })
        theme_shots.append((theme, shots, asr_all))

    rewrite_items = []
    flat_shots = []
    for theme, shots, _ in theme_shots:
        for shot in shots:
            rewrite_items.append({
                "theme": theme.get("name", ""),
                "ocr": shot["ocr"], "asr": shot["asr"],
            })
            flat_shots.append(shot)
    # 优先用外部传入的转述（异步增强场景）；否则按 rewrite 决定是否调 LLM
    if rewrites is not None:
        rewritten = list(rewrites) + [""] * max(0, len(rewrite_items) - len(rewrites))
    else:
        # rewrite=False 时跳过 LLM，直接用画面文字兜底（主流程快速出 PPT）
        rewritten = rewrite_highlights(rewrite_items) if rewrite else [""] * len(rewrite_items)
    for shot, hl in zip(flat_shots, rewritten):
        shot["highlight"] = hl or _shorten(shot["ocr"], 48) or _shorten(shot["asr"], 48) or "详见对应原图"

    # ===== 逐主题分页渲染：每页最多 9 张，同主题截图集中 =====
    PER_PAGE = 9
    for theme, shots, asr_all in theme_shots:
        pages = [shots[i:i + PER_PAGE] for i in range(0, len(shots), PER_PAGE)] or [[]]
        for page_no, page_shots in enumerate(pages, 1):
            s = prs.slides.add_slide(blank)
            add_band(s, 0, 0.85, (24, 52, 92))
            title = theme.get("name", "")
            if len(pages) > 1:
                title += f"（{page_no}/{len(pages)}）"
            add_text(s, 0.5, 0.08, 12.3, 0.68, title,
                     size=22, bold=True, color=(255, 255, 255))
            claim = _shorten(theme.get("one_line_claim", ""), 90)
            add_text(s, 0.5, 0.92, 12.3, 0.45, claim, size=12, bold=True)

            cols, thumb_w, thumb_h = 3, 3.9, 1.58
            gap_x, grid_top = 0.25, 1.42
            cell_h = 2.12
            for i, shot in enumerate(page_shots):
                image_path = Path(output_dir) / shot["path"]
                if not image_path.exists():
                    continue
                col, row = i % cols, i // cols
                left = 0.5 + col * (thumb_w + gap_x)
                top = grid_top + row * cell_h
                try:
                    s.shapes.add_picture(str(image_path), Inches(left), Inches(top),
                                         width=Inches(thumb_w), height=Inches(thumb_h))
                except Exception:
                    continue
                # 【亮点：专业转述】，时间戳小字置前便于回溯
                caption = f"[{shot['ts']}] 【亮点：{_shorten(shot['highlight'], 56)}】"
                add_text(s, left + 0.05, top + thumb_h + 0.02, thumb_w - 0.1, 0.5,
                         caption, size=6.5, color=(70, 70, 70))

            text_top = grid_top + ((len(page_shots) + cols - 1) // cols) * cell_h + 0.02
            if text_top < 7.15 and asr_all and page_no == 1:
                add_text(s, 0.5, text_top, 12.3, max(0.2, 7.3 - text_top),
                         "解读：" + _shorten(asr_all, 110), size=8, color=(110, 110, 110))

    prs.save(path)
    return path

def _img_src(output_dir_name: str, rel_path: str) -> str:
    """把输出目录内的相对路径转成前端可访问的静态 URL。"""
    if not rel_path:
        return ""
    return f"/static/{output_dir_name}/{rel_path}"


def _preview_html(title: str, subtitle: str, body_html: str) -> str:
    """自包含的浅色速览页（含基本样式），供 iframe srcDoc 渲染。"""
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{{box-sizing:border-box}}body{{margin:0;padding:24px;background:#f6f6f3;color:#1f2937;
font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
h1{{font-size:22px;margin:0 0 4px}}.sub{{color:#6b7280;font-size:13px;margin-bottom:20px}}
.theme{{margin:0 0 28px}}h2{{font-size:17px;margin:0 0 4px;color:#18345c}}
h2 em{{font-size:12px;color:#9ca3af;font-style:normal;font-weight:400}}
.claim{{font-size:12px;color:#4b5563;margin:0 0 12px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}}
.card{{margin:0;background:#fff;border:1px solid #e5e7eb;border-radius:8px;overflow:hidden}}
.thumb{{width:100%;aspect-ratio:16/9;background:#eef1f5;overflow:hidden}}
.thumb img{{width:100%;height:100%;object-fit:cover;display:block}}
figcaption{{padding:8px 10px;font-size:11px;line-height:1.5}}
figcaption b{{display:block;color:#18345c;font-size:11px}}
figcaption span{{color:#6b7280;display:block;margin-top:2px}}
</style></head><body>
<h1>{title}</h1><div class="sub">{subtitle}</div>{body_html}
</body></html>"""


def build_slides_preview_html(output_dir: str) -> str:
    """原图报告：全部幻灯片的图片网格速览（供报告页 iframe 展示）。"""
    slides_path = Path(output_dir) / "slides.json"
    if not slides_path.exists():
        return ""
    try:
        slides = json.loads(slides_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not slides:
        return ""
    name = Path(output_dir).name
    cards = []
    for sl in slides:
        src = _img_src(name, sl.get("path", ""))
        ocr = _shorten(str(sl.get("ocr_text") or ""), 60)
        cards.append(
            '<figure class="card">'
            f'<div class="thumb"><img loading="lazy" src="{src}" alt="{sl.get("slide_id", "")}"></div>'
            f'<figcaption><b>{sl.get("slide_id", "")} · {sl.get("timestamp_text", "")}</b>'
            f'<span>{ocr}</span></figcaption></figure>'
        )
    return _preview_html("发布会原图报告", f"共 {len(slides)} 页幻灯片", "".join(cards))


def build_highlights_preview_html(output_dir: str) -> str:
    """亮点报告：按主题聚合的图片版 PPT 速览（供报告页 iframe 展示）。"""
    threads_path = Path(output_dir) / "theme_threads.json"
    if not threads_path.exists():
        return ""
    try:
        themes = json.loads(threads_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not themes:
        return ""
    name = Path(output_dir).name
    sections = []
    for th in themes[:12]:
        shots = [(e.get("path", ""), e.get("timestamp_text", ""), str(e.get("text") or ""))
                 for e in th.get("evidence", []) if e.get("type") == "slide" and e.get("path")]
        if not shots:
            continue
        figs = []
        for path, ts, txt in shots[:9]:
            src = _img_src(name, path)
            figs.append(
                '<figure class="card">'
                f'<div class="thumb"><img loading="lazy" src="{src}" alt=""></div>'
                f'<figcaption><b>{ts}</b><span>{_shorten(txt, 40)}</span></figcaption></figure>'
            )
        sections.append(
            '<section class="theme">'
            f'<h2>{th.get("name", "")} <em>（{th.get("evidence_count", 0)} 条证据）</em></h2>'
            f'<p class="claim">{_shorten(th.get("one_line_claim", ""), 80)}</p>'
            f'<div class="grid">{"".join(figs)}</div></section>'
        )
    if not sections:
        return ""
    return _preview_html("发布会亮点报告", f"共 {len(themes)} 个亮点主题", "".join(sections))


def slide_capture_enabled() -> bool:
    return os.getenv("VIDEO_DEVOUR_SLIDE_CAPTURE", "").lower() in ("1", "true", "yes")


def run_slide_capture(video_path: str, output_dir: str, force: bool = False) -> dict:
    """抓取全部幻灯片并导出 PDF。幂等：已有 slides.json 时默认复用。

    可被后台线程在 ASR 阶段提前调用；postprocess 兜底再调一次时也只会复用，
    不会重复解码视频。
    """
    slides_path = Path(output_dir) / "slides.json"
    if not force and slides_path.exists():
        try:
            slides = json.loads(slides_path.read_text(encoding="utf-8"))
            if slides:
                from backend.algorithm.slide_capture import export_slides_pdf
                return {"slides": len(slides), "reused": True,
                        "pdf": export_slides_pdf(output_dir, slides)}
        except Exception as e:
            logging.warning("复用 slides.json 失败，将重新抓取: %s", e)
    from backend.algorithm.slide_capture import capture_slides, export_slides_pdf
    stats = capture_slides(video_path, output_dir)
    slides = []
    if slides_path.exists():
        slides = json.loads(slides_path.read_text(encoding="utf-8"))
    stats["pdf"] = export_slides_pdf(output_dir, slides)
    return stats


def run_postprocess(output_dir: str, video_path: str = None) -> dict:
    """执行全部 P2 后处理，返回产物路径。"""
    slide_stats = {}
    with timing.track("步骤13-15_P2后处理", category="postprocess"):
        # 幻灯片抓取：正常由 pipeline 提前并行完成；这里仅兜底（幂等复用）
        if video_path and slide_capture_enabled():
            try:
                slide_stats = run_slide_capture(video_path, output_dir)
            except Exception as e:
                logging.error("幻灯片抓取失败，不影响其余产物: %s", e, exc_info=True)
                slide_stats = {"error": str(e)}

        metas = extract_keyframe_ocr(output_dir)
        themes = build_theme_threads(output_dir, metas)
        pdf_path = export_keyframe_pdf(output_dir, metas)
        # 主流程不调 LLM 转述：PPT 用画面文字兜底秒出，专业转述交给任务结束后的异步增强
        ppt_path = export_highlights_ppt(output_dir, themes, metas, rewrite=False)
    result = {
        "keyframes_meta": str(Path(output_dir) / "keyframes_meta.json"),
        "theme_threads": str(Path(output_dir) / "theme_threads.json"),
        "keyframes_pdf": pdf_path,
        "highlights_pptx": ppt_path,
        "slides": slide_stats,
    }
    logging.info("P2 后处理完成: %s", result)
    return result


def _async_rewrite_worker(output_dir: str):
    """后台线程：为亮点 PPT 生成专业转述并重建 PPT。失败只记状态，不影响任务。"""
    status_path = Path(output_dir) / "highlight_rewrite_status.json"
    def write_status(state: str, detail: dict = None):
        payload = {"state": state, "detail": detail or {}}
        try:
            status_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    try:
        write_status("running")
        themes_path = Path(output_dir) / "theme_threads.json"
        metas_path = Path(output_dir) / "keyframes_meta.json"
        asr_index = _load_asr_index(output_dir)
        themes = json.loads(themes_path.read_text(encoding="utf-8")) if themes_path.exists() else []
        metas = json.loads(metas_path.read_text(encoding="utf-8")) if metas_path.exists() else []

        items = []
        for theme in themes:
            for e in theme.get("evidence", []):
                if e.get("type") == "slide" and e.get("path"):
                    items.append({
                        "theme": theme.get("name", ""),
                        "ocr": str(e.get("text") or ""),
                        "asr": _asr_near(asr_index, int(e.get("timestamp_ms") or 0)),
                    })
        if not items:
            write_status("skipped", {"reason": "no slide evidence"})
            return

        rewritten = rewrite_highlights(items)
        done = sum(1 for x in rewritten if x)
        if done == 0:
            write_status("failed", {"reason": "all rewrites failed", "items": len(items)})
            return

        # 重建 PPT：直接把转述文案传给渲染函数（顺序与收集时一致）
        export_highlights_ppt(output_dir, themes, metas, rewrite=False, rewrites=rewritten)
        write_status("done", {"items": len(items), "rewritten": done})
        logging.info("异步亮点转述完成：%d/%d 条", done, len(items))
    except Exception as e:
        logging.warning("异步亮点转述失败: %s", e, exc_info=True)
        write_status("failed", {"error": str(e)})


def start_async_highlight_rewrite(output_dir: str) -> bool:
    """任务完成后启动亮点转述异步增强；不阻塞调用方。"""
    if os.getenv("VIDEO_DEVOUR_ASYNC_REWRITE", "1").lower() not in ("1", "true", "yes"):
        return False
    try:
        import threading
        t = threading.Thread(
            target=_async_rewrite_worker, args=(output_dir,),
            name="highlight-rewrite", daemon=True,
        )
        t.start()
        logging.info("亮点转述异步增强已启动（不阻塞任务完成）")
        return True
    except Exception as e:
        logging.warning("启动异步亮点转述失败: %s", e)
        return False
