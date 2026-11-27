# -*- coding: utf-8 -*-
"""窗口卡片单元测试（不依赖 Docker / 外部模型）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm.window_cards import (
    _parse_card_response,
    build_window_cards,
    expand_matched_data,
)


class FakeLLM:
    def get_response(self, prompt, system_message=None):
        return '```json\n{"summary":"测试摘要","key_points":["要点一","要点二"],"entities":[{"name":"零重力座椅","type":"配置","detail":"前排"}],"uncertain":[]}\n```'


def test_parse_card_response():
    data = _parse_card_response('```json\n{"summary":"ok","key_points":[]}\n```')
    assert data["summary"] == "ok"
    assert _parse_card_response("not json") is None
    print("PASS parse_card_response")


def test_build_and_expand():
    dialogue = []
    for i in range(25):
        dialogue.append({
            "speaker": "SPEAKER_spk0",
            "start": float(i * 10),
            "end": float(i * 10 + 9),
            "text": f"第{i + 1}句字幕内容。",
            "sentences": [{"start": i * 10, "end": i * 10 + 9, "text": f"第{i + 1}句字幕内容。"}],
        })
    cards, synthetic = build_window_cards(
        dialogue, FakeLLM(), window_seconds=100, max_workers=1
    )
    assert len(cards) == 3, len(cards)
    assert len(synthetic) == 3
    assert synthetic[0]["original_start_index"] == 0
    assert synthetic[-1]["original_end_index"] == 25

    matched = {"章节一": [synthetic[0]], "章节二": synthetic[1:]}
    expanded = expand_matched_data(matched, cards, dialogue)
    assert len(expanded["章节一"]) == 10
    assert len(expanded["章节二"]) == 15
    assert expanded["章节二"][0]["text"] == dialogue[10]["text"]
    print("PASS build_window_cards + expand_matched_data")


def test_fallback():
    class BadLLM:
        def get_response(self, prompt, system_message=None):
            raise RuntimeError("model down")

    dialogue = [{"start": 0.0, "end": 5.0, "text": "测试字幕。", "speaker": "spk0"}]
    cards, _ = build_window_cards(dialogue, BadLLM(), window_seconds=60, max_workers=1)
    assert cards[0]["card"].get("fallback") is True
    print("PASS extractive fallback")


if __name__ == "__main__":
    test_parse_card_response()
    test_build_and_expand()
    test_fallback()
    print("ALL WINDOW CARD TESTS PASSED")
