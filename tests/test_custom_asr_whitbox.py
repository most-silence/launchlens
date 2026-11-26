# -*- coding: utf-8 -*-
"""自定义 ASR 白盒测试：工厂分支、字段注入、响应归一化。"""
import sys

sys.path.insert(0, "/app")

from backend.algorithm import settings_store
from backend.devour.asr_factory import create_asr_engine
from backend.devour.asr_engine_custom import VideoDevourASRCustom


def test_normalize_with_segments():
    engine = VideoDevourASRCustom(api_key="test", base_url="http://mock/v1")
    result = {
        "text": "你好，欢迎来到发布会。",
        "segments": [
            {"start": 0.0, "end": 1.2, "text": "你好，"},
            {"start": 1.2, "end": 3.0, "text": "欢迎来到发布会。"},
        ],
    }
    out = engine.normalize_result(result, 3.0)
    assert len(out) == 2
    assert out[0]["start_time"] == 0.0
    assert out[1]["end_time"] == 3.0
    assert out[0]["spk_id"] == "spk0"
    print("PASS normalize_result with verbose_json segments")


def test_normalize_plain_text_fallback():
    engine = VideoDevourASRCustom(api_key="test", base_url="http://mock/v1")
    out = engine.normalize_result({"text": "第一段。第二段！"}, 4.0)
    assert len(out) == 2
    assert out[0]["sentence"] == "第一段。"
    assert out[-1]["end_time"] == 4.0
    print("PASS normalize_result plain-text fallback")


def test_factory_custom_branch(monkeypatch=None):
    original = settings_store.load_settings
    settings_store.load_settings = lambda: {
        "asr_mode": "online",
        "online_asr_provider": "custom",
        "asr_api_key": "test-key",
        "asr_api_url": "http://mock-asr:8099/v1",
        "asr_model_type": "whisper-large-v3",
    }
    try:
        engine = create_asr_engine()
        assert isinstance(engine, VideoDevourASRCustom)
        assert engine.model == "whisper-large-v3"
        assert engine.base_url == "http://mock-asr:8099/v1"
        print("PASS asr_factory custom branch")
    finally:
        settings_store.load_settings = original


if __name__ == "__main__":
    test_normalize_with_segments()
    test_normalize_plain_text_fallback()
    test_factory_custom_branch()
    print("ALL WHITEBOX TESTS PASSED")
