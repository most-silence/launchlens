# -*- coding: utf-8 -*-
"""窗口卡片：把长转写压缩成 5-10 分钟结构化证据单元。

设计目标：
- 大纲阶段不再一次性读取 4 小时转写，而是读取窗口卡片；
- 卡片仍保留时间边界，章节边界可映射回原始 ASR 块；
- 任意卡片生成失败时降级为抽取式摘要，保证流水线不中断。
"""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from backend.algorithm import timing

_CARD_SYSTEM = (
    "你是汽车发布会内容结构化助手。只输出严格 JSON，不要解释，不要代码块。"
    "必须忠于输入字幕，不补造原文没有的事实；数字、型号、人名必须原样保留。"
)

_CARD_PROMPT = """下面是一段汽车发布会视频的连续字幕（已按时间排序）。
请把这段内容压缩成一张结构化窗口卡片。

要求：
1. summary：2-4 句连贯中文，概括本窗口讲了什么，保留具体产品名、数字和结论。
2. key_points：3-8 条要点，每条必须具体，含数字/名称/机制/结论之一。
3. entities：抽取出现的车型、技术、供应商、价格、参数等实体；没有则空数组。
4. uncertain：口播不清或前后矛盾的内容；没有则空数组。
5. 只输出 JSON，格式如下：
{"summary":"...","key_points":["..."],"entities":[{"name":"...","type":"...","detail":"..."}],"uncertain":["..."]}

字幕：
---
{dialogue}
---
"""


def _window_bounds(dialogue, window_seconds):
    """按固定时间窗分组，返回 [(start, end, [chunk...])]。"""
    windows = []
    current = []
    current_window = None
    for chunk in dialogue:
        start = float(chunk.get("start") or 0.0)
        index = int(start // window_seconds)
        if current_window is None:
            current_window = index
        if index != current_window:
            windows.append(current)
            current = []
            current_window = index
        current.append(chunk)
    if current:
        windows.append(current)
    result = []
    for items in windows:
        start = min(float(c.get("start") or 0.0) for c in items)
        end = max(float(c.get("end") or start) for c in items)
        result.append((start, end, items))
    return result


def _format_dialogue(items):
    lines = []
    for chunk in items:
        start = int(float(chunk.get("start") or 0.0))
        end = int(float(chunk.get("end") or start))
        lines.append(f"[{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}] {chunk.get('text', '')}")
    return "\n".join(lines)


def _parse_card_response(text):
    """从 LLM 输出中稳健提取 JSON。"""
    if not text:
        return None
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("summary"):
        return None
    data.setdefault("key_points", [])
    data.setdefault("entities", [])
    data.setdefault("uncertain", [])
    if not isinstance(data["key_points"], list):
        data["key_points"] = []
    if not isinstance(data["entities"], list):
        data["entities"] = []
    if not isinstance(data["uncertain"], list):
        data["uncertain"] = []
    return data


def _extractive_card(items):
    """无 LLM 或调用失败时的抽取式兜底。"""
    text = "".join(c.get("text", "") for c in items)
    points = [c.get("text", "") for c in items[:6] if c.get("text")]
    return {
        "summary": text[:260],
        "key_points": points,
        "entities": [],
        "uncertain": [],
        "fallback": True,
    }


def _card_to_chunk(card, index, start, end, items):
    """把卡片转成大纲阶段可用的伪字幕块。"""
    lines = [f"窗口{index + 1}小结：{card.get('summary', '').strip()}"]
    points = card.get("key_points") or []
    if points:
        lines.append("要点：" + "；".join(str(p).strip() for p in points[:8]))
    entities = card.get("entities") or []
    if entities:
        names = [str(e.get("name", "")).strip() for e in entities if isinstance(e, dict)]
        names = [n for n in names if n]
        if names:
            lines.append("实体：" + "、".join(names[:12]))
    uncertain = card.get("uncertain") or []
    if uncertain:
        lines.append("存疑：" + "；".join(str(u).strip() for u in uncertain[:3]))
    text = "\n".join(lines)
    return {
        "speaker": "窗口摘要",
        "start": start,
        "end": end,
        "text": text,
        "sentences": [{"start": start, "end": end, "text": text}],
        "window_index": index,
        "window_start": start,
        "window_end": end,
        "original_start_index": 0,
        "original_end_index": 0,
        "_source_items": len(items),
    }


def build_window_cards(dialogue, llm, window_seconds=600, max_workers=3):
    """返回 (cards, synthetic_dialogue)。

    cards 每项含 window_index / start_ms / end_ms / card / chunk。
    synthetic_dialogue 用于 LLM 大纲生成，长度远小于原始 dialogue。
    """
    bounds = _window_bounds(dialogue, window_seconds)
    logging.info("窗口卡片：共 %s 个窗口（每窗 %ss）", len(bounds), window_seconds)

    def make_card(index, start, end, items):
        with timing.track(f"窗口卡片生成_{index + 1}", category="llm"):
            try:
                prompt = _CARD_PROMPT.replace("{dialogue}", _format_dialogue(items))
                response = llm.get_response(prompt, system_message=_CARD_SYSTEM)
                card = _parse_card_response(response)
                if not card:
                    logging.warning("窗口卡片 %s 的 LLM 输出不可解析，使用抽取式兜底", index + 1)
                    card = _extractive_card(items)
            except Exception as e:
                logging.warning("窗口卡片 %s 生成失败，使用抽取式兜底: %s", index + 1, e)
                card = _extractive_card(items)
        return index, start, end, items, card

    results = {}
    if max_workers > 1 and len(bounds) > 1:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(bounds))) as pool:
            futures = [
                pool.submit(make_card, i, start, end, items)
                for i, (start, end, items) in enumerate(bounds)
            ]
            for future in as_completed(futures):
                index, start, end, items, card = future.result()
                results[index] = (start, end, items, card)
    else:
        for i, (start, end, items) in enumerate(bounds):
            index, start, end, items, card = make_card(i, start, end, items)
            results[index] = (start, end, items, card)

    cards = []
    synthetic = []
    cursor = 0
    for i, (start, end, items) in enumerate(bounds):
        _, _, _, card = results[i]
        chunk = _card_to_chunk(card, i, start, end, items)
        chunk["original_start_index"] = cursor
        cursor += len(items)
        chunk["original_end_index"] = cursor
        cards.append({
            "window_index": i,
            "start_ms": int(start * 1000),
            "end_ms": int(end * 1000),
            "card": card,
            "chunk": chunk,
        })
        synthetic.append(chunk)
    return cards, synthetic


def expand_matched_data(matched_synthetic, cards, original_dialogue):
    """把 {标题:[窗口块]} 展开成 {标题:[原始字幕块]}。"""
    expanded = {}
    for heading, chunks in matched_synthetic.items():
        indices = set()
        for chunk in chunks:
            start = chunk.get("original_start_index")
            end = chunk.get("original_end_index")
            if start is None or end is None:
                continue
            indices.update(range(int(start), min(int(end), len(original_dialogue))))
        expanded[heading] = [original_dialogue[i] for i in sorted(indices)]
    return expanded
