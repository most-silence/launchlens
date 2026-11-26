# -*- coding: utf-8 -*-
"""
VideoDevour ASR Engine - 自定义 OpenAI 兼容接口

通过 /audio/transcriptions 调用任意兼容服务（自建 FunASR 服务、Whisper API、
企业内网 ASR 网关等）。配置形式与 LLM/VLM 一致：API Key + Base URL + Model。

输出格式与 offline / DashScope / StepFun 引擎完全一致：
{"transcript": [{"index", "spk_id", "sentence", "start_time", "end_time"}]}
"""
import logging
import os
import random
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, List

from backend.algorithm import timing
from backend.runtime import paths as _rt_paths

DEFAULT_CHUNK_SECONDS = 60
MAX_CONCURRENCY = 4
MAX_RETRIES = 3
_SENTENCE_ENDINGS = "。！？!?；;"
_SENTENCE_PERIOD = "."


class VideoDevourASRCustom:
    """自定义 OpenAI 兼容 ASR 引擎。"""

    def __init__(self, api_key: str = None, base_url: str = None,
                 model: str = "whisper-large-v3", chunk_seconds: int = DEFAULT_CHUNK_SECONDS):
        self.api_key = api_key or os.getenv("ASR_API_KEY", "")
        self.base_url = (base_url or os.getenv("ASR_API_URL", "") or "").rstrip("/")
        self.model = model
        self.chunk_seconds = max(10, int(chunk_seconds or DEFAULT_CHUNK_SECONDS))
        if not self.api_key:
            raise ValueError(
                "未配置自定义 ASR API Key。请在控制台（/settings）填写 asr_api_key，"
                "或设置环境变量 ASR_API_KEY。"
            )
        if not self.base_url:
            raise ValueError(
                "未配置自定义 ASR 接口地址。请在控制台（/settings）填写 asr_api_url，"
                "或设置环境变量 ASR_API_URL。"
            )
        logging.info(
            "自定义 ASR 引擎初始化完成（模型: %s, base_url: %s, chunk=%ss）",
            self.model, self.base_url, self.chunk_seconds,
        )

    # ------------------------------------------------------------------
    # 音频处理
    # ------------------------------------------------------------------
    def _extract_audio(self, video_path: str, workdir: str) -> tuple:
        """抽取 16kHz 单声道 WAV，返回 (wav_path, duration_seconds)。"""
        wav_path = os.path.join(workdir, "audio.wav")
        cmd = [
            _rt_paths.ffmpeg_path(), "-i", video_path,
            "-vn", "-ac", "1", "-ar", "16000", "-y", wav_path,
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"ffmpeg 抽音轨失败: {e.stderr[-500:] if e.stderr else e}")
        except FileNotFoundError:
            raise RuntimeError("未找到 ffmpeg，请先安装")

        probe = [
            _rt_paths.ffprobe_path(), "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", wav_path,
        ]
        try:
            duration = float(subprocess.run(
                probe, check=True, capture_output=True, text=True
            ).stdout.strip())
        except Exception:
            duration = 0.0
        return wav_path, duration

    def _make_chunks(self, wav_path: str, duration: float, workdir: str) -> List[tuple]:
        """按固定时长切块，返回 [(chunk_path, start_seconds, chunk_duration)]。"""
        if duration <= 0:
            return [(wav_path, 0.0, self.chunk_seconds)]
        chunks = []
        total = int(duration // self.chunk_seconds) + (1 if duration % self.chunk_seconds else 0)
        for i in range(total):
            start = i * self.chunk_seconds
            length = min(self.chunk_seconds, duration - start)
            if length <= 0.2:
                continue
            path = os.path.join(workdir, f"chunk_{i:05d}.wav")
            cmd = [
                _rt_paths.ffmpeg_path(), "-ss", f"{start:.3f}", "-i", wav_path,
                "-t", f"{length:.3f}", "-ac", "1", "-ar", "16000", "-y", path,
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            chunks.append((path, start, length))
        return chunks or [(wav_path, 0.0, duration)]

    # ------------------------------------------------------------------
    # 接口调用
    # ------------------------------------------------------------------
    def _client(self):
        from openai import OpenAI
        return OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=120.0)

    def _transcribe_once(self, client, path: str):
        with open(path, "rb") as fh:
            try:
                return client.audio.transcriptions.create(
                    model=self.model, file=fh, response_format="verbose_json"
                )
            except Exception as first_error:
                if "response_format" not in str(first_error).lower():
                    raise
                fh.seek(0)
                return client.audio.transcriptions.create(model=self.model, file=fh)

    def _transcribe_chunk(self, path: str):
        """带指数退避重试的单块转写。"""
        last_error = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                with timing.track(f"自定义ASR单段识别(第{attempt}次)", category="asr"):
                    return self._transcribe_once(self._client(), path)
            except Exception as e:
                last_error = e
                if attempt == MAX_RETRIES:
                    break
                wait = min(30, (2 ** attempt) + random.uniform(0, 1))
                logging.warning("自定义 ASR 第 %s 段失败，%.1f 秒后重试: %s", attempt, wait, e)
                time.sleep(wait)
        raise RuntimeError(f"自定义 ASR 识别失败（已重试 {MAX_RETRIES} 次）: {last_error}")

    # ------------------------------------------------------------------
    # 结果归一化
    # ------------------------------------------------------------------
    @staticmethod
    def _split_sentences(text: str) -> List[str]:
        sentences, buf = [], ""
        for i, ch in enumerate(text):
            buf += ch
            if ch in _SENTENCE_ENDINGS:
                sentences.append(buf.strip())
                buf = ""
            elif ch == _SENTENCE_PERIOD:
                nxt = text[i + 1] if i + 1 < len(text) else " "
                prev = buf[-2] if len(buf) >= 2 else ""
                if nxt.isspace() and (prev.isalnum() or prev in ")]"):
                    sentences.append(buf.strip())
                    buf = ""
        if buf.strip():
            sentences.append(buf.strip())
        return [s for s in sentences if s]

    def normalize_result(self, result, chunk_duration: float) -> List[Dict]:
        """把兼容接口的响应统一成项目 transcript schema。"""
        text = ""
        segments = None
        if isinstance(result, dict):
            text = result.get("text") or ""
            segments = result.get("segments")
        else:
            text = getattr(result, "text", "") or ""
            segments = getattr(result, "segments", None)

        if segments:
            out = []
            for seg in segments:
                if isinstance(seg, dict):
                    seg_text = (seg.get("text") or "").strip()
                    start = float(seg.get("start") or 0.0)
                    end = float(seg.get("end") or start)
                else:
                    seg_text = (getattr(seg, "text", "") or "").strip()
                    start = float(getattr(seg, "start", 0.0) or 0.0)
                    end = float(getattr(seg, "end", start) or start)
                if not seg_text:
                    continue
                out.append({
                    "spk_id": "spk0",
                    "sentence": seg_text,
                    "start_time": round(start, 2),
                    "end_time": round(max(start, min(end, chunk_duration)), 2),
                })
            if out:
                return out

        sentences = self._split_sentences((text or "").strip())
        if not sentences:
            return []
        total_chars = sum(len(s) for s in sentences) or 1
        cursor, out = 0.0, []
        for idx, sent in enumerate(sentences):
            span = chunk_duration * (len(sent) / total_chars)
            start = cursor
            end = chunk_duration if idx == len(sentences) - 1 else min(cursor + span, chunk_duration)
            cursor = end
            out.append({
                "spk_id": "spk0",
                "sentence": sent,
                "start_time": round(start, 2),
                "end_time": round(end, 2),
            })
        return out

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def devour_video(self, video_path: str) -> dict:
        workdir = tempfile.mkdtemp(prefix="videodevour_custom_asr_")
        try:
            wav_path, duration = self._extract_audio(video_path, workdir)
            chunks = self._make_chunks(wav_path, duration, workdir)
            logging.info("自定义 ASR 开始处理，共 %s 段（时长 %.1fs）", len(chunks), duration)

            results = {}
            with ThreadPoolExecutor(max_workers=min(MAX_CONCURRENCY, len(chunks))) as pool:
                future_map = {pool.submit(self._transcribe_chunk, c[0]): i for i, c in enumerate(chunks)}
                for future in as_completed(future_map):
                    i = future_map[future]
                    try:
                        results[i] = future.result()
                        logging.info("自定义 ASR 第 %s/%s 段完成", i + 1, len(chunks))
                    except Exception as e:
                        logging.error("自定义 ASR 第 %s 段失败: %s", i + 1, e)
                        results[i] = None

            transcript = []
            for i, (_, chunk_start, chunk_length) in enumerate(chunks):
                if not results.get(i):
                    continue
                for seg in self.normalize_result(results[i], chunk_length):
                    seg["index"] = len(transcript) + 1
                    seg["start_time"] = round(seg["start_time"] + chunk_start, 2)
                    seg["end_time"] = round(seg["end_time"] + chunk_start, 2)
                    transcript.append(seg)

            if not transcript:
                raise RuntimeError("自定义 ASR 未识别出任何内容（音频可能没有语音）")

            total_text = "".join(seg["sentence"] for seg in transcript)
            text_stats = {
                "total_segments": len(transcript),
                "total_chars": len(total_text),
                "avg_segment_duration": sum(
                    seg["end_time"] - seg["start_time"] for seg in transcript
                ) / len(transcript),
                "provider": "custom",
                "model": self.model,
            }
            logging.info("自定义 ASR 完成，共 %s 句", len(transcript))
            return {
                "transcript": transcript,
                "video_path": video_path,
                "processed_at": datetime.now().isoformat(),
                "text_stats": text_stats,
            }
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
