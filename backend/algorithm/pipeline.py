# -*- coding: utf-8 -*-
"""
This module contains the core pipeline logic for processing videos.
"""
import logging
import os
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from backend.runtime import paths as runtime_paths
from backend.algorithm.chapter_alignment import align_outline_chunks

# Local imports from the project
# settings_store 需最先导入：它负责把 backend/algorithm 加入 sys.path 并引导 config 模块
from backend.algorithm import settings_store
from backend.algorithm.data_processor import ASRProcessor
from backend.algorithm.llm_handler import LLMHandler
import backend.algorithm.outline_handler as outline_handler
import backend.algorithm.video_handler as video_handler
import backend.algorithm.image_processor as image_processor
import backend.algorithm.config as config
from backend.algorithm import timing
from backend.algorithm.window_cards import build_window_cards, expand_matched_data
from backend.algorithm.postprocess import run_postprocess, slide_capture_enabled

def _setup_environment(video_path: str):
    """Initializes directories and logging for a new pipeline run."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    video_name = os.path.splitext(os.path.basename(video_path))[0]
    
    main_output_folder = f"frames_{video_name}_{timestamp}"
    main_output_path = os.path.join(config.OUTPUT_DIR, main_output_folder)
    os.makedirs(main_output_path, exist_ok=True)

    # Configure logging
    log_file_path = os.path.join(main_output_path, 'processing.log')
    logger = logging.getLogger()
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
    
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    
    file_handler = logging.FileHandler(log_file_path, encoding='utf-8')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    
    logging.info(f"="*60)
    logging.info(f"开始处理流程 - 时间戳: {timestamp}")
    logging.info(f"视频文件: {video_path}")
    logging.info(f"输出目录: {main_output_path}")
    logging.info(f"="*60)
    
    return main_output_path, video_name, timestamp

def _run_asr_and_process(video_path: str, video_name: str, main_output_path: str, asr_engine=None):
    """Runs ASR on the video and processes the result."""
    logging.info("--- 步骤 0 & 1: 语音识别与数据处理 ---")
    if asr_engine is None:
        # 按运行时设置创建引擎（offline=本地 Paraformer / online=DashScope 云端）
        from backend.devour.asr_factory import create_asr_engine
        asr_engine = create_asr_engine()
    asr_result = asr_engine.devour_video(video_path)
    asr_result_path = os.path.join(main_output_path, f"{video_name}_asr_result.json")
    with open(asr_result_path, 'w', encoding='utf-8') as f:
        json.dump([asr_result], f, ensure_ascii=False, indent=2)
    logging.info(f"ASR结果已保存到: {asr_result_path}")
    
    processor = ASRProcessor(asr_result_path)
    processed_dialogue = processor.process()
    if not processed_dialogue:
        logging.warning("处理后的对话为空。")
    logging.info("--- ASR数据处理完成 ---")
    return processed_dialogue

def _resolve_use_semantic() -> bool:
    """
    解析大纲匹配策略（settings.json 的 outline_match_strategy）。

    - string:   强制字符串匹配，不加载 sentence-transformers/torch（轻量包推荐）
    - semantic: 强制语义匹配（依赖缺失时由 matcher 自行降级）
    - auto:     依赖可用则语义匹配，否则字符串匹配（默认）
    """
    try:
        strategy = settings_store.load_settings().get("outline_match_strategy", "auto")
    except Exception as e:
        logging.warning(f"读取匹配策略失败，回退 auto: {e}")
        strategy = "auto"

    if strategy == "string":
        logging.info("大纲匹配策略: string（纯字符串匹配，不加载本地语义模型）")
        return False
    if strategy == "semantic":
        logging.info("大纲匹配策略: semantic（强制语义匹配）")
        return True

    from backend.algorithm.text_similarity_matcher import is_semantic_available
    use_semantic = is_semantic_available()
    logging.info(f"大纲匹配策略: auto（语义匹配{'可用' if use_semantic else '不可用，回退字符串匹配'}）")
    return use_semantic


def _generate_and_match_outline(processed_dialogue: list, main_output_path: str, education_level: str = None):
    """Generates an outline and matches dialogue chunks to its headings.

    VIDEO_DEVOUR_HIERARCHICAL_SUMMARY=1 时先生成窗口卡片，用卡片做大纲，
    再把章节边界映射回原始 ASR 块；否则保持原有一次性大纲行为。
    """
    logging.info("--- 步骤 2, 3, 4: 生成大纲并匹配文本块 ---")
    llm = LLMHandler(education_level=education_level)
    hierarchical = os.getenv("VIDEO_DEVOUR_HIERARCHICAL_SUMMARY", "").lower() in (
        "1", "true", "yes"
    )
    outline_input = processed_dialogue
    chapter_range = None
    cards = []

    if hierarchical and len(processed_dialogue) > 12:
        window_seconds = int(os.getenv("VIDEO_DEVOUR_WINDOW_CARD_SECONDS", "600") or 600)
        with timing.track("步骤2a_窗口卡片生成", category="llm"):
            cards, outline_input = build_window_cards(
                processed_dialogue, llm, window_seconds=window_seconds, max_workers=3
            )
        Path(main_output_path, "window_cards.json").write_text(
            json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        window_count = len(cards)
        if window_count <= 6:
            chapter_range = "5-8"
        else:
            chapter_range = f"8-{min(30, max(10, window_count))}"
        logging.info(
            "分层摘要已启用：%s 个窗口卡片，大纲章节范围 %s", window_count, chapter_range
        )
    elif hierarchical:
        logging.info("字幕块不足 12 个，分层摘要回退到一次性大纲")

    outline = llm.get_outline(outline_input, chapter_range=chapter_range)
    # LLM 失败时 get_outline 可能返回错误文本而非 Markdown（如「错误：调用 LLM 失败…」）。
    # 此时用已生成的窗口卡片兜底，避免单点超时毁掉整个长任务。
    if not outline or not re.search(r"^#{1,6}\s+\S", str(outline), re.MULTILINE):
        if hierarchical and len(processed_dialogue) > 12 and cards:
            logging.warning("大纲生成失败（无有效标题），使用 %d 个窗口卡片兜底", len(cards))
            outline = _fallback_outline_from_cards(cards)
        else:
            logging.warning("大纲生成失败且无窗口卡片可兜底")
    outline_handler.save_outline(outline, output_dir=main_output_path)

    headings_with_level = outline_handler.parse_headings_from_outline(outline)
    if not headings_with_level:
        logging.warning("在大纲中未找到标题，跳过匹配。")
        return None, None, None, None

    headings = [title for level, title in headings_with_level]
    matched = align_outline_chunks(
        outline, outline_input, getattr(llm, "chapter_starts", None)
    )
    if hierarchical and len(processed_dialogue) > 12:
        matched_data = expand_matched_data(matched, cards, processed_dialogue)
        logging.info("章节边界已从窗口卡片映射回原始 ASR 块")
    else:
        matched_data = matched
    return matched_data, headings_with_level, headings, outline

def _fallback_outline_from_cards(cards: list) -> str:
    """大纲 LLM 失败时的兜底：用窗口卡片拼一个合法 Markdown 大纲。

    标题用时间范围（稳定可靠，不依赖 LLM），后续章节匹配、详细大纲、
    各类报告仍可正常生成——总比整个任务中止强。接口恢复后可重新处理覆盖。
    """
    def _mmss(ms):
        s = int((ms or 0) / 1000)
        return f"{s // 60:02d}:{s % 60:02d}"

    lines = ["# 视频内容要点", ""]
    for c in cards:
        start, end = c.get("start_ms"), c.get("end_ms")
        lines.append(f"## 章节 {int(c.get('window_index', 0)) + 1}（{_mmss(start)}–{_mmss(end)}）")
        summary = str((c.get("card") or {}).get("summary") or "").strip()
        if summary:
            lines.append(summary[:300])
        lines.append("")
    return "\n".join(lines)


def _background_slide_capture(video_path: str, output_dir: str) -> dict:
    """后台线程入口：抓全部幻灯片 + 导出 PDF，失败不抛出（由调用方读结果）。"""
    try:
        from backend.algorithm.postprocess import run_slide_capture
        stats = run_slide_capture(video_path, output_dir)
        logging.info("后台幻灯片抓取完成: %s", stats)
        return stats
    except Exception as e:
        logging.error("后台幻灯片抓取失败: %s", e, exc_info=True)
        return {"error": str(e)}


def run_full_pipeline(video_path: str, asr_engine=None, education_level: str = None,
                      progress_callback=None, media_ready_callback=None, managed_source=False,
                      fast_mode: bool = False):
    """处理前统一轻量视频；回调仅在真实阶段发生时触发。

    fast_mode（极速模式）：跳过抽帧与 VLM 画面分析，ASR 后直接出纯文字报告（更快、不加图）。
    """
    tracker = None
    main_output_path = None
    slide_executor = None

    def progress(percent, message, stage):
        if progress_callback:
            progress_callback(percent, message, stage)

    try:
        # 应用控制台设置（密钥/模型/ASR模式），education_level 缺省取设置中的默认值
        settings_store.apply_to_config()
        if education_level is None:
            education_level = settings_store.load_settings().get("default_education_level", "高中")
        logging.info(f"本次处理参数: asr_mode={settings_store.load_settings().get('asr_mode')}, "
                     f"education_level={education_level}, fast_mode={fast_mode}")

        main_output_path, video_name, timestamp = _setup_environment(video_path)

        # 启动本任务的耗时追踪（落盘到任务输出目录）
        tracker = timing.start_tracking(video_name)

        skip_prepare = os.getenv("VIDEO_DEVOUR_SKIP_VIDEO_PREPARE", "").lower() in (
            "1", "true", "yes"
        )
        with timing.track("步骤0_视频准备"):
            source = Path(video_path)
            if skip_prepare:
                # 直通模式：不整片重编码，ASR 与精确 seek 抽帧都直接读源文件。
                # 适合已有 H.264/AAC 封装的发布会录播；可省去 4 小时视频约 15 分钟转码。
                progress(30, "已跳过全片压缩，使用源视频…", "preparing_video")
                info = video_handler.probe_video(source)
                prepared = dict(
                    path=str(source),
                    profile="source-passthrough",
                    original_bytes=source.stat().st_size,
                    size=source.stat().st_size,
                    reused=True,
                    skip_prepare=True,
                    **info,
                )
                logging.info(
                    "已启用源视频直通（VIDEO_DEVOUR_SKIP_VIDEO_PREPARE），"
                    "跳过 720p/10fps 全片重编码；关键帧仍会在后续阶段缩放到 720p 以内"
                )
                video_path = prepared['path']
            else:
                progress(16, "正在压缩视频（最高 720p / 10 帧）…", "preparing_video")
                if managed_source:
                    # 仅 API 的 uploads 副本可替换。CLI/外部路径始终保留原件。
                    if source.resolve().parent != (runtime_paths.data_root() / "uploads").resolve():
                        raise ValueError("只允许替换应用 uploads 目录中的视频副本")
                    destination = source.with_suffix('.mp4')
                else:
                    destination = Path(main_output_path) / 'processing_video.mp4'
                prepared = video_handler.prepare_video(
                    source, destination,
                    progress=lambda fraction: progress(
                        16 + int(14 * fraction), f"视频压缩 {int(fraction * 100)}%（720p / 10 帧）",
                        "preparing_video"),
                )
                video_path = prepared['path']
                if (managed_source and source != destination
                        and Path(video_path).resolve() != source.resolve()):
                    # 纯音频直通时 video_path 即源文件本身，不能删除
                    source.unlink()
            Path(main_output_path, 'media_profile.json').write_text(
                json.dumps(prepared, ensure_ascii=False, indent=2), encoding='utf-8')
            if media_ready_callback:
                media_ready_callback(prepared)

        # 幻灯片抓取只依赖视频文件，与 ASR / 大纲 / 关键帧均无关。
        # 提前到此处并后台并行，避免排到流程末尾串行执行（4h 可省约 15 分钟）。
        slide_future = None
        slide_executor = None
        # 纯音频 / 极速模式无画面需求；其余（含源视频直通）均可并行抓取
        if slide_capture_enabled() and not fast_mode and not prepared.get('audio_only'):
            try:
                slide_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slides")
                slide_future = slide_executor.submit(
                    _background_slide_capture, video_path, main_output_path
                )
                logging.info("幻灯片抓取已在后台与 ASR 并行启动")
            except Exception as e:
                logging.warning("后台幻灯片抓取启动失败，将由后处理兜底: %s", e)
                slide_future = None

        progress(30, "正在进行语音识别…", "asr")
        with timing.track("步骤1-2_ASR与数据处理"):
            processed_dialogue = _run_asr_and_process(video_path, video_name, main_output_path, asr_engine)
        if not processed_dialogue:
            raise ValueError("ASR处理后对话为空，流程中止。")

        skip_frames = bool(prepared.get('audio_only') or fast_mode)
        skip_label = "音频内容" if prepared.get('audio_only') else "极速模式"

        _run_report_stages(processed_dialogue, main_output_path, education_level, progress,
                           skip_frames=skip_frames, skip_label=skip_label,
                           video_path=video_path, prepared=prepared)

        # 后台幻灯片任务：报告阶段通常已跑完此刻，等待并落盘结果供状态接口读取
        slide_stats = {}
        if slide_future is not None:
            try:
                slide_stats = slide_future.result()
                Path(main_output_path, "slide_capture_status.json").write_text(
                    json.dumps(slide_stats, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                logging.warning("后台幻灯片任务结果读取失败: %s", e)
            finally:
                if slide_executor:
                    slide_executor.shutdown(wait=False)

        if os.getenv("VIDEO_DEVOUR_P2_EXPORT", "").lower() in ("1", "true", "yes") and not skip_frames:
            try:
                progress(96, "正在生成关键帧 PDF 与亮点 PPT…", "postprocess")
                p2_outputs = run_postprocess(main_output_path, video_path=video_path)
                Path(main_output_path, "p2_outputs.json").write_text(
                    json.dumps(p2_outputs, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as e:
                logging.error("P2 后处理失败，主报告不受影响: %s", e, exc_info=True)

        # 质量与配额基线：纯本地计算，失败不影响主流程。
        # 注意：配额基线读 timing_report.json，必须先强制落盘，
        # 否则评估时该文件尚未写出，配额全为 0（历史 bug）。
        try:
            from backend.algorithm import timing as _timing
            _tracker = _timing.current_tracker()
            if _tracker:
                _tracker.write_reports(main_output_path)
        except Exception as e:
            logging.warning("评估前落盘耗时报告失败: %s", e)
        try:
            from backend.algorithm.evaluation import run_evaluation
            eval_data = run_evaluation(main_output_path)
            logging.info("评估基线完成：召回 %.1f%%，溯源 %.1f%%",
                         eval_data["quality"]["core_param_recall"] * 100,
                         eval_data["quality"]["assertion_trace_rate"] * 100)
        except Exception as e:
            logging.warning("评估基线生成失败: %s", e)

        # 亮点专业转述：任务已具备全部产物，异步增强不阻塞完成态。
        # 失败只写 highlight_rewrite_status.json，不影响报告与任务状态。
        try:
            from backend.algorithm.postprocess import start_async_highlight_rewrite
            start_async_highlight_rewrite(main_output_path)
        except Exception as e:
            logging.warning("启动异步亮点转述失败: %s", e)

        logging.info(f"\n" + "="*60)
        logging.info(f"处理流程成功完成 - 时间戳: {timestamp}")
        logging.info(f"="*60)

        return {"video_path": video_path, "output_dir": main_output_path, "media_profile": prepared}

    except Exception as e:
        logging.error(f"处理流程中发生错误: {e}", exc_info=True)
        print(f"处理失败，发生未知错误: {e}")
        # 重新抛出：调用方（API/skill）依赖异常区分成败，
        # 吞掉异常会让失败任务被误标为"处理完成"
        raise

    finally:
        # 异常路径兜底：确保后台幻灯片线程不泄漏（正常路径已 shutdown）
        try:
            if slide_executor is not None:
                slide_executor.shutdown(wait=False)
        except Exception:
            pass
        if tracker is not None and main_output_path:
            tracker.write_reports(main_output_path)


def _run_report_stages(processed_dialogue: list, main_output_path: str, education_level,
                       progress, skip_frames: bool = False, skip_label: str = "音频内容",
                       video_path: str = None, prepared: dict = None):
    """
    共享后半程：大纲生成与匹配 → 详细大纲 →（帧阶段）→ 最终/详细报告。

    skip_frames=True 时跳过抽帧、去重与 VLM（纯音频输入 / 极速模式 / 会议转写），
    video_path 与 prepared 仅在抽帧分支使用。
    """
    progress(45, "正在生成大纲并定位章节…", "generating_outline")
    with timing.track("步骤3-4_大纲生成与匹配"):
        matched_data, headings_with_level, headings, outline = _generate_and_match_outline(
            processed_dialogue, main_output_path, education_level
        )
    if not matched_data:
        raise ValueError("文本块与大纲匹配失败，流程中止。")

    logging.info("--- 步骤 5: 生成详细大纲 ---")
    with timing.track("步骤5_生成详细大纲"):
        detailed_outline_path = outline_handler.generate_detailed_outline(
            outline, headings, matched_data, output_dir=main_output_path
        )

    if skip_frames:
        # 纯音频（播客）/ 极速模式 / 会议转写：没有画面需求，跳过抽帧与 VLM，直接进入报告生成
        progress(60, f"{skip_label}，跳过画面分析…", "extracting_frames")
        logging.info(f"--- {skip_label}，跳过抽帧与 VLM 画面分析 ---")
    else:
        progress(60, "正在按章节直接提取画面…", "extracting_frames")
        with timing.track("步骤6-7_章节直接抽帧"):
            video_handler.extract_frames_by_headings(
                headings_with_level, matched_data, video_path, main_output_path,
                duration=prepared['duration'],
                progress=lambda done, total: progress(
                    60 + int(12 * done / total), f"章节抽帧 {done}/{total}", "extracting_frames"),
            )

        logging.info("--- 步骤 8: 处理并筛选帧 ---")
        progress(73, "正在筛选重复画面…", "extracting_frames")
        with timing.track("步骤8_帧去重处理"):
            image_processor.process_all_frames(output_dir=main_output_path)

        logging.info("--- 步骤 9: 使用VLM选择关键帧 ---")
        progress(78, "正在选择关键画面…", "vlm_analysis")
        with timing.track("步骤9_VLM关键帧选择"):
            selected_keyframes = image_processor.select_keyframes_with_vlm(
                headings_with_level, main_output_path
            )

        if selected_keyframes:
            logging.info("--- 步骤 10: 更新大纲，添加关键帧 ---")
            with timing.track("步骤10_大纲插入关键帧"):
                outline_handler.update_detailed_outline_with_keyframes(
                    detailed_outline_path, selected_keyframes
                )

    logging.info("--- 步骤 11: 生成最终报告 ---")
    progress(86, "正在生成学习笔记…", "generating_report")
    with timing.track("步骤11_生成最终报告"):
        outline_handler.generate_final_report(detailed_outline_path, main_output_path,
                                              education_level=education_level)

    logging.info("--- 步骤 12: 生成详细报告（视频原文+笔记对照）---")
    progress(92, "正在生成原文对照报告…", "generating_report")
    with timing.track("步骤12_生成详细报告"):
        outline_handler.generate_detailed_report(
            detailed_outline_path, main_output_path,
            education_level=education_level,
            headings_with_level=headings_with_level,
            matched_data=matched_data,
            dialogue=processed_dialogue,
        )


def run_meeting_pipeline(task_id: str, meeting_data: dict, education_level: str = None,
                         progress_callback=None):
    """
    腾讯会议转写 → 报告管线（无媒体文件）。

    tmeet 转写已在调用方（worker）转为 processed_dialogue，这里对齐 ASR 产物契约
    落盘后复用共享报告阶段（天然 skip_frames，无画面可抽）。

    Args:
        task_id: 任务 ID；输出目录为 frames_{task_id}_{ts}（对齐 _task_has_report 判定契约）
        meeting_data: fetch_meeting_transcript 的返回（dialogue / duration_seconds / subject 等）
    """
    tracker = None
    main_output_path = None

    def progress(percent, message, stage):
        if progress_callback:
            progress_callback(percent, message, stage)

    try:
        settings_store.apply_to_config()
        if education_level is None:
            education_level = settings_store.load_settings().get("default_education_level", "高中")

        # 虚拟路径仅供命名：video_name=task_id，使输出目录与任务报告判定对齐
        main_output_path, video_name, timestamp = _setup_environment(f"{task_id}.mp4")
        tracker = timing.start_tracking(video_name)

        dialogue = meeting_data.get("dialogue") or []
        if not dialogue:
            raise ValueError("会议转写为空，流程中止。")

        # 对齐 ASR 产物契约（ASRProcessor 兼容 v2 transcript 结构）
        progress(30, "转写已就绪，开始生成大纲…", "asr")
        spk_index = {}   # 会议实名 → spk 序号（产物文件更可读）
        for d in dialogue:
            if d.get("speaker") and d["speaker"] not in spk_index:
                spk_index[d["speaker"]] = f"spk{len(spk_index)}"
        asr_result = {
            "transcript": [
                {"index": i, "spk_id": spk_index.get(d.get("speaker", ""), "spk0"),
                 "sentence": d["text"],
                 "start_time": d["start"], "end_time": d["end"]}
                for i, d in enumerate(dialogue)
            ],
            "video_path": "",
            "source_platform": "tencent_meeting",
            "meeting_subject": meeting_data.get("subject", ""),
            "processed_at": datetime.now().isoformat(),
        }
        asr_result_path = os.path.join(main_output_path, f"{video_name}_asr_result.json")
        with open(asr_result_path, 'w', encoding='utf-8') as f:
            json.dump([asr_result], f, ensure_ascii=False, indent=2)
        logging.info(f"会议转写已保存到: {asr_result_path}")

        media_profile = {
            "path": "",
            "profile": "meeting-transcript",
            "audio_only": True,
            "reused": True,
            "duration": meeting_data.get("duration_seconds", 0),
            "source_platform": "tencent_meeting",
            "meeting_subject": meeting_data.get("subject", ""),
        }
        Path(main_output_path, 'media_profile.json').write_text(
            json.dumps(media_profile, ensure_ascii=False, indent=2), encoding='utf-8')

        _run_report_stages(dialogue, main_output_path, education_level, progress,
                           skip_frames=True, skip_label="会议转写（无画面）")

        logging.info(f"会议转写报告流程成功完成 - 时间戳: {timestamp}")
        return {"video_path": "", "output_dir": main_output_path, "media_profile": media_profile}

    except Exception as e:
        logging.error(f"会议转写处理流程中发生错误: {e}", exc_info=True)
        raise

    finally:
        if tracker is not None and main_output_path:
            tracker.write_reports(main_output_path)
