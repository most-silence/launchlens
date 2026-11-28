# -*- coding: utf-8 -*-
"""LLM 多模型链容错测试：按顺序切换，成功后记住可用模型。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.algorithm import settings_store
settings_store.apply_to_config()
from backend.algorithm import llm_handler as lh

lh.MAX_RETRIES = 2
lh.BASE_RETRY_DELAY = 0.01


class FakeAgent:
    built = []
    def __init__(self, system_message, model=None, **kwargs):
        self.model = model
        self.timeout = isinstance(model, str) and "FAIL" in model
        FakeAgent.built.append(model)
    def step(self, prompt):
        if self.timeout:
            raise RuntimeError("Request timed out.")
        class R:
            msg = type("M", (), {"content": "备用模型成功"})()
        return R()


def _handler(models):
    h = lh.LLMHandler.__new__(lh.LLMHandler)   # 绕过真实初始化
    h.models = models
    h.model_index = 0
    h.model = models[0][1]
    lh.ChatAgent = FakeAgent
    return h


def test_switch_to_next():
    FakeAgent.built.clear()
    h = _handler([("MAIN_FAIL", "MAIN_FAIL"), ("BACKUP_OK", "BACKUP_OK")])
    result = h._call_with_retry("sys", "prompt", "测试切换")
    assert result == "备用模型成功", result
    assert h.model_index == 1, f"应记住可用模型索引: {h.model_index}"
    assert FakeAgent.built[0] == "MAIN_FAIL" and FakeAgent.built[-1] == "BACKUP_OK"
    # 第二次调用应直接从可用模型开始
    FakeAgent.built.clear()
    h._call_with_retry("sys", "prompt", "测试记忆")
    assert FakeAgent.built == ["BACKUP_OK"], FakeAgent.built
    print("PASS switch to next + remember")


def test_all_fail_raises():
    FakeAgent.built.clear()
    h = _handler([("MAIN_FAIL", "MAIN_FAIL"), ("ALSO_FAIL", "ALSO_FAIL")])
    try:
        h._call_with_retry("sys", "prompt", "测试全失败")
        assert False, "应抛出异常"
    except RuntimeError as e:
        assert "timed out" in str(e)
    print("PASS all models fail raises")


def test_parse_model_endpoints():
    raw = '[{"model":"m1"},{"model":"m2","api_key":"k2","api_url":"http://x"}]'
    eps = settings_store.parse_model_endpoints("llm", {"llm_models": raw,
        "llm_api_key": "default_k", "llm_api_url": "http://default"})
    assert len(eps) == 2, eps
    assert eps[0]["api_key"] == "default_k", eps       # 继承默认
    assert eps[1]["api_key"] == "k2", eps              # 自定义覆盖
    assert eps[1]["api_url"] == "http://x", eps
    assert settings_store.parse_model_endpoints("llm", {"llm_models": ""}) == []
    print("PASS parse model endpoints")


if __name__ == "__main__":
    test_switch_to_next()
    test_all_fail_raises()
    test_parse_model_endpoints()
    print("ALL LLM BACKUP TESTS PASSED")
